"""Gateway transport — every request rides ``graph.sdk.gateway_client()``.

Three call shapes, matching how protoBanana dispatches:

- ``generate``  → POST /images/generations (JSON) — gen
- ``edit``      → POST /images/edits (multipart) — edit / inpaint / region /
  bgremove / outpaint. The endpoint is single-image by OpenAI spec, so extra
  inputs and knobs ride extra form fields (``mask_image`` data URL,
  ``grounding``, outpaint margins) exactly like the OpenAI
  SDK's ``extra_body`` does.
- ``chat_compose`` → POST /chat/completions on the multiref alias —
  the only channel that accepts 2–3 reference images (multiref).
- ``chat_stream_text`` → POST /chat/completions with ``stream: true``, the
  concatenated text deltas — for long text outputs (an SVG of 10k+ tokens)
  that a non-streamed call would lose to Cloudflare's ~100 s 524.

Raises httpx errors / RuntimeError; tools translate to readable strings.
"""

from __future__ import annotations

import base64
import json
import re

_cfg: dict = {}

_DATA_URL_RE = re.compile(r"data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)")


def configure(cfg: dict) -> None:
    _cfg.clear()
    _cfg.update(cfg)


def _client():
    from graph.sdk import gateway_client

    return gateway_client(timeout=float(_cfg.get("timeout_s", 300)))


def _first_b64(payload: dict) -> bytes:
    data = (payload.get("data") or [{}])[0].get("b64_json") or ""
    if not data:
        raise RuntimeError(f"gateway returned no image data: {str(payload)[:200]}")
    return base64.b64decode(data)


async def generate(model: str, prompt: str, size: str, *, seed: int | None = None,
                   negative_prompt: str | None = None, fields: dict | None = None) -> bytes:
    payload: dict = {"model": model, "prompt": prompt, "size": size, "n": 1,
                     "response_format": "b64_json"}
    # LiteLLM (1.83) drops the OpenAI-standard `size` before it reaches a
    # CustomLLM provider like protoBanana — the backend then guesses a size from
    # aspect words in the prompt ("wide" → 1216x832). Non-standard keys DO pass
    # through, so the dimensions also ride as width/height (protoBanana#48).
    try:
        w, h = (int(v) for v in size.lower().split("x", 1))
        payload["width"], payload["height"] = w, h
    except (ValueError, AttributeError):
        pass
    payload.update({k: v for k, v in (fields or {}).items()
                    if k not in {"model", "prompt", "n", "response_format"} and v is not None})
    if seed is not None:
        payload["seed"] = seed
    if negative_prompt:
        payload["negative_prompt"] = negative_prompt
    async with _client() as client:
        resp = await client.post("/images/generations", json=payload)
        resp.raise_for_status()
        return _first_b64(resp.json())


async def edit(model: str, prompt: str, image: bytes, *, fields: dict | None = None,
               mask: bytes | None = None) -> bytes:
    form: dict = {"model": model, "prompt": prompt, "response_format": "b64_json"}
    for key, value in (fields or {}).items():
        if value is not None:
            form[key] = str(value)
    if mask is not None:
        # A data-URL form field, not a `mask` file: the LiteLLM proxy drops the
        # OpenAI mask file before custom providers (protoBanana #54).
        form["mask_image"] = "data:image/png;base64," + base64.b64encode(mask).decode()
    files = [("image", ("image.png", image, "image/png"))]
    async with _client() as client:
        resp = await client.post("/images/edits", data=form, files=files)
        resp.raise_for_status()
        return _first_b64(resp.json())


async def chat_compose(model: str, prompt: str, images: list[bytes], *,
                       fields: dict | None = None) -> bytes:
    content: list[dict] = [{"type": "text", "text": prompt}]
    for raw in images:
        b64 = base64.b64encode(raw).decode()
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"}})
    payload = {"model": model, "messages": [{"role": "user", "content": content}]}
    payload.update({k: v for k, v in (fields or {}).items()
                    if k not in {"model", "messages"} and v is not None})
    async with _client() as client:
        resp = await client.post("/chat/completions", json=payload)
        resp.raise_for_status()
        text = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
    match = _DATA_URL_RE.search(text)
    if not match:
        raise RuntimeError(f"chat route returned no image: {text[:200]}")
    return base64.b64decode(match.group(1))


async def chat_stream_text(model: str, content: list[dict], *, fields: dict | None = None,
                           timeout_s: float | None = None) -> str:
    """Stream a chat completion over SSE and return the concatenated text.

    Bytes keep flowing for the whole generation, so a long output doesn't hit
    the proxy's idle cutoff. HTTP errors raise ``httpx.HTTPStatusError`` with
    the body already read, so ``tools._err`` can render it."""
    from graph.sdk import gateway_client

    payload: dict = {"model": model, "messages": [{"role": "user", "content": content}],
                     "stream": True}
    payload.update({k: v for k, v in (fields or {}).items()
                    if k not in {"model", "messages", "stream"} and v is not None})
    timeout = float(timeout_s if timeout_s is not None else _cfg.get("timeout_s", 300))
    parts: list[str] = []
    async with gateway_client(timeout=timeout) as client:
        async with client.stream("POST", "/chat/completions", json=payload) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                resp.raise_for_status()
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                choices = chunk.get("choices") if isinstance(chunk, dict) else None
                if not choices:
                    continue
                delta = (choices[0] or {}).get("delta") or {}
                text = delta.get("content")
                if isinstance(text, str):
                    parts.append(text)
    return "".join(parts)
