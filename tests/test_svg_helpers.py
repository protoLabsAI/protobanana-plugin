"""Host-free tests for the vectorize foundations: the streamed chat transport
(client.chat_stream_text), the square pad (imaging.pad_square) and the SVG
post-processing module (svg.py). The gateway is an httpx MockTransport behind
a stubbed ``graph.sdk.gateway_client``."""

import asyncio
import importlib
import io
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw  # Pillow ships with protoAgent core

sys.path.insert(0, str(Path(__file__).parent))
from _plugin_testkit import FakeRegistry, install_host_stubs, load_plugin

install_host_stubs()
ROOT = Path(__file__).resolve().parents[1]
SVG_NS = "http://www.w3.org/2000/svg"


@pytest.fixture()
def mod():
    module = load_plugin(ROOT, "protobanana")
    module.register(FakeRegistry({"show_model": False}, plugin_id="protobanana", plugin_dir=ROOT))
    return module


def sub(mod, name):
    return importlib.import_module(f"{mod.__name__}.{name}")


def sse(*events) -> bytes:
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n"
                   for e in events).encode()


def install_gateway(monkeypatch, handler):
    seen = {}

    def factory(**kw):
        seen["kw"] = kw
        return httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 base_url="https://gateway.example")

    monkeypatch.setattr(sys.modules["graph.sdk"], "gateway_client", factory)
    return seen


# ------------------------------------------------------------ chat_stream_text

def test_chat_stream_text_concatenates_deltas_and_sends_stream(mod, monkeypatch):
    client = sub(mod, "client")
    requests = []

    def handler(request):
        requests.append(request)
        body = sse(
            {"choices": [{"delta": {"role": "assistant"}}]},
            {"choices": [{"delta": {"content": "<svg "}}]},
            {"usage": {"prompt_tokens": 5}},  # choice-less chunk
            {"choices": []},
            {"choices": [{"delta": {"content": "viewBox=\"0 0 1 1\">"}}]},
            {"choices": [{"delta": {"content": "</svg>"}, "finish_reason": "stop"}]},
            "[DONE]",
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    seen = install_gateway(monkeypatch, handler)
    content = [{"type": "text", "text": "vectorize"}]
    out = asyncio.run(client.chat_stream_text(
        "unlimited-svg", content, fields={"max_tokens": 16000, "temperature": 0.2},
        timeout_s=42))
    assert out == '<svg viewBox="0 0 1 1"></svg>'
    assert len(requests) == 1
    req = requests[0]
    assert req.method == "POST" and req.url.path == "/chat/completions"
    payload = json.loads(req.content)
    assert payload["stream"] is True
    assert payload["model"] == "unlimited-svg"
    assert payload["messages"] == [{"role": "user", "content": content}]
    assert payload["max_tokens"] == 16000 and payload["temperature"] == 0.2
    assert seen["kw"]["timeout"] == 42


def test_chat_stream_text_defaults_to_configured_timeout(mod, monkeypatch):
    client = sub(mod, "client")
    client.configure({"timeout_s": 77})
    seen = install_gateway(monkeypatch, lambda r: httpx.Response(200, content=sse("[DONE]")))
    assert asyncio.run(client.chat_stream_text("m", [])) == ""
    assert seen["kw"]["timeout"] == 77.0


@pytest.mark.parametrize("status,body,expected", [
    (404, json.dumps({"error": {"message": "model unlimited-svg not found"}}),
     "Error: gateway returned 404 (alias missing from the gateway model_list?): "
     "model unlimited-svg not found"),
    (524, "<html><body>A timeout occurred</body></html>",
     "Error: the image server took longer than the gateway's ~100s limit (HTTP 524)"),
])
def test_chat_stream_text_errors_map_through_tools_err(mod, monkeypatch, status, body, expected):
    client = sub(mod, "client")
    install_gateway(monkeypatch, lambda r: httpx.Response(status, content=body.encode()))
    with pytest.raises(httpx.HTTPStatusError) as info:
        asyncio.run(client.chat_stream_text("unlimited-svg", []))
    assert info.value.response.status_code == status
    assert mod.tools._err(info.value).startswith(expected)


# ----------------------------------------------------------------- pad_square

def test_pad_square_transparent_wide_image(mod):
    imaging = sub(mod, "imaging")
    src = Image.new("RGBA", (1000, 500), (0, 0, 0, 0))
    ImageDraw.Draw(src).rectangle((400, 200, 600, 300), fill=(200, 0, 0, 255))
    buf = io.BytesIO()
    src.save(buf, format="PNG")

    data, box, orig = imaging.pad_square(buf.getvalue())
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    out = Image.open(io.BytesIO(data)).convert("RGB")
    assert out.size == (2048, 2048)
    assert orig == (1000, 500)
    for got, want in zip(box, (0, 512, 2048, 1024)):
        assert abs(got - want) <= 1
    assert out.getpixel((10, 600)) == (255, 255, 255)  # was transparent → white
    assert out.getpixel((1024, 1024))[0] > 150  # the red square survived
    assert out.getpixel((1024, 100)) == (127, 127, 127)  # grey pad above
    assert out.getpixel((1024, 1900)) == (127, 127, 127)  # grey pad below


def test_pad_square_applies_exif_orientation(mod):
    imaging = sub(mod, "imaging")
    src = Image.new("RGB", (400, 200), (10, 20, 30))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90° CW on display
    buf = io.BytesIO()
    src.save(buf, format="JPEG", exif=exif)
    _, box, orig = imaging.pad_square(buf.getvalue(), size=512)
    assert orig == (200, 400)
    assert box == (128, 0, 256, 512)


def test_pad_square_requires_pillow(mod, monkeypatch):
    imaging = sub(mod, "imaging")
    monkeypatch.setattr(imaging, "_pil", lambda: None)
    with pytest.raises(RuntimeError, match="Pillow is required"):
        imaging.pad_square(b"whatever")


# -------------------------------------------------------------------- extract

def test_extract_finds_svg_in_chatter(mod):
    svg = sub(mod, "svg")
    doc = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="5" height="5"/></svg>'
    text = f"Sure! Here is your vector:\n```svg\n{doc}\n```\nLet me know."
    assert svg.extract(text) == doc


def test_extract_skips_a_broken_attempt(mod):
    svg = sub(mod, "svg")
    good = '<svg viewBox="0 0 1 1"><g/></svg>'
    assert svg.extract(f'<svg><g></svg> then {good}') == good


def test_extract_rejects_truncated_and_malformed(mod):
    svg = sub(mod, "svg")
    with pytest.raises(ValueError):
        svg.extract('here: <svg viewBox="0 0 10 10"><rect width="5"/>')
    with pytest.raises(ValueError):
        svg.extract('<svg viewBox="0 0 10 10"><rect width="5"></svg>')
    with pytest.raises(ValueError):
        svg.extract("no vector at all")


# ------------------------------------------------------------ crop_to_content

def test_crop_to_content_square_viewbox(mod):
    svg = sub(mod, "svg")
    doc = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2048 2048" '
           'width="2048" height="2048"><rect width="10" height="10"/></svg>')
    out = svg.crop_to_content(doc, (0, 512, 2048, 1024), 2048, (1000, 500))
    root = ET.fromstring(out)
    assert root.get("viewBox") == "0 512 2048 1024"
    assert root.get("width") == "1000" and root.get("height") == "500"
    assert "ns0:" not in out


def test_crop_to_content_scales_into_viewbox_units(mod):
    svg = sub(mod, "svg")
    doc = '<svg viewBox="0 0 1024 1024"><rect width="1" height="1"/></svg>'
    out = svg.crop_to_content(doc, (0, 512, 2048, 1024), 2048, (1000, 500))
    root = ET.fromstring(out)
    assert root.tag == f"{{{SVG_NS}}}svg"
    assert root.get("viewBox") == "0 256 1024 512"


def test_crop_to_content_square_size_without_viewbox(mod):
    svg = sub(mod, "svg")
    doc = '<svg xmlns="http://www.w3.org/2000/svg" width="2048px" height="2048"><g/></svg>'
    root = ET.fromstring(svg.crop_to_content(doc, (512, 0, 1024, 2048), 2048, (500, 1000)))
    assert root.get("viewBox") == "512 0 1024 2048"
    assert (root.get("width"), root.get("height")) == ("500", "1000")


def test_crop_to_content_leaves_non_square_unchanged(mod):
    svg = sub(mod, "svg")
    doc = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2048 1024"><g/></svg>'
    assert svg.crop_to_content(doc, (0, 512, 2048, 1024), 2048, (1000, 500)) == doc
    no_frame = '<svg xmlns="http://www.w3.org/2000/svg"><g/></svg>'
    assert svg.crop_to_content(no_frame, (0, 512, 2048, 1024), 2048, (1000, 500)) == no_frame


# ------------------------------------------------------------------- sanitize

def test_sanitize_strips_active_content(mod):
    svg = sub(mod, "svg")
    doc = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'viewBox="0 0 10 10" onload="alert(1)">'
        '<script>alert(2)</script>'
        '<defs><circle id="frag" r="1"/></defs>'
        '<foreignObject width="5" height="5"><div xmlns="http://www.w3.org/1999/xhtml">x</div>'
        '</foreignObject>'
        '<rect width="5" height="5" onclick="steal()" fill="red"/>'
        '<a href="https://evil.example/"><rect width="1" height="1"/></a>'
        '<a href="javascript:alert(3)"><rect width="1" height="1"/></a>'
        '<use xlink:href="#frag"/>'
        '<use href="#frag"/>'
        '<image href="data:image/png;base64,AAAA" width="1" height="1"/>'
        '<image xlink:href="http://tracker.example/p.png" width="1" height="1"/>'
        '<set attributeName="href" to="javascript:alert(4)"/>'
        '</svg>'
    )
    out = svg.sanitize(doc)
    assert "ns0:" not in out
    assert "<script" not in out and "alert" not in out
    assert "foreignObject" not in out
    assert "onclick" not in out and "onload" not in out
    assert "https://evil.example" not in out and "tracker.example" not in out
    assert 'xlink:href="#frag"' in out
    assert 'href="#frag"' in out
    assert "data:image/png;base64,AAAA" in out
    root = ET.fromstring(out)
    assert root.tag == f"{{{SVG_NS}}}svg"
    assert root.find(f"{{{SVG_NS}}}rect").get("fill") == "red"


def test_sanitize_adds_namespace_to_bare_svg(mod):
    svg = sub(mod, "svg")
    out = svg.sanitize('<svg viewBox="0 0 1 1"><path d="M0 0L1 1"/></svg>')
    assert out.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "ns0:" not in out


# ---------------------------------------------------------------------- stats

def test_stats_counts_elements_and_text(mod):
    svg = sub(mod, "svg")
    doc = ('<svg xmlns="http://www.w3.org/2000/svg"><g><rect/><text>A<tspan>b</tspan></text>'
           '</g><text>C</text></svg>')
    assert svg.stats(doc) == {"elements": 6, "text_elements": 2}
