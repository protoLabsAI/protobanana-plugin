"""Vectorization contract against a stubbed gateway."""
# ruff: noqa: F811
import base64
import io
import xml.etree.ElementTree as ET

import httpx
import pytest
from PIL import Image

from test_tools import plugin, run  # noqa: F401


@pytest.fixture()
def source():
    buf = io.BytesIO()
    Image.new("RGBA", (1000, 500), (255, 0, 0, 0)).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@pytest.mark.parametrize("kind,temp", [("drawing", 0), ("photo", 0.6)])
def test_vectorize(plugin, monkeypatch, source, kind, temp):
    mod, reg = plugin

    async def chat(model, content, *, fields, timeout_s):
        assert model == "protolabs/unlimited-svg"
        assert timeout_s == 900
        assert fields == dict(max_tokens=30000, top_p=1, top_k=0,
                              repetition_penalty=1, temperature=temp)
        assert content[1] == {"type": "text", "text": "<image> SVG:"}
        assert content[0]["type"] == "image_url"
        raw = base64.b64decode(content[0]["image_url"]["url"].split(",")[1])
        im = Image.open(io.BytesIO(raw))
        assert im.format == "PNG" and im.size == (2048, 2048)
        assert im.getpixel((0, 0)) == (127, 127, 127)
        assert im.getpixel((1024, 1024)) == (255, 255, 255)
        return ('Here it is <svg viewBox="0 0 2048 2048"><script>bad()</script>'
                '<g><rect width="10" height="20"/><text>Hello</text></g></svg> done')

    monkeypatch.setattr(mod.client, "chat_stream_text", chat)
    def forbidden(*args, **kwargs):
        pytest.fail("SVG must not enter raster history or finishing")
    monkeypatch.setattr(mod.tools, "_finish", forbidden)
    monkeypatch.setattr(mod.tools.history, "record_agent", forbidden)
    result = run(mod.tools.vectorize_image.ainvoke(dict(image_ref=source, kind=kind)))
    assert len(reg.saved_media) == 1
    raw, mime, meta = reg.saved_media[0]
    assert mime == "image/svg+xml"
    assert meta == dict(tool="vectorize_image", model="protolabs/unlimited-svg",
                        image=source, kind=kind)
    root = ET.fromstring(raw)
    assert root.get("width") == "1000" and root.get("height") == "500"
    assert root.get("viewBox") == "0 512 2048 1024"
    assert b"script" not in raw
    assert "4 elements, 1 text elements" in result
    assert "`fake-media-1`" in result
    assert "![Vectorized image](/media/fake-media-1.svg?sig=fake)" in result
    assert "<svg" not in result and "Hello" not in result
    assert ("stylized" in result) == (kind == "photo")
    assert not reg.emitted


@pytest.mark.parametrize("failure", ["truncated", "kind", "524", "pillow"])
def test_errors(plugin, monkeypatch, source, failure):
    mod, reg = plugin
    error = httpx.HTTPStatusError("bad", request=httpx.Request("POST", "https://gateway"),
                                 response=httpx.Response(524))
    async def chat(*args, **kwargs):
        if failure == "524":
            raise error
        return "private chatter <svg><text>unfinished"
    monkeypatch.setattr(mod.client, "chat_stream_text", chat)
    if failure == "pillow":
        monkeypatch.setattr(mod.tools.imaging, "_pil", lambda: None)
    result = run(mod.tools.vectorize_image.ainvoke(
        dict(image_ref=source, kind="invalid" if failure == "kind" else "drawing")))
    assert result.startswith("Error:")
    assert not reg.saved_media
    if failure == "524":
        assert result == mod.tools._err(error)
    elif failure == "kind":
        assert "drawing" in result and "photo" in result
    elif failure == "pillow":
        assert "Pillow" in result
    else:
        assert "incomplete" in result and 'kind="photo"' in result
        assert "private chatter" not in result
