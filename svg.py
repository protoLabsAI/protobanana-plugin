"""SVG post-processing for vectorize results (stdlib only).

A vectorizing chat model answers with text that *contains* an SVG drawn on a
square canvas (the input is padded square before it is sent). These helpers
turn that text into a file that is safe to show and matches the input's frame:

- ``extract``          pulls the first well-formed ``<svg>…</svg>`` out of the
  model's chatter;
- ``crop_to_content``  maps the padded content box back into the SVG's own
  ``viewBox`` units, so the grey padding falls outside the view and the
  width/height are the original image's;
- ``sanitize``         drops script-bearing parts (``<script>``,
  ``<foreignObject>``, ``on*`` handlers, external/``javascript:`` hrefs);
- ``stats``            counts elements, for a caption.

Every function that rewrites serializes with the SVG namespace as the default
(and ``xlink`` under its usual prefix), so the output never grows ``ns0:``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

_SVG_RE = re.compile(r"<svg\b", re.IGNORECASE)
_END_RE = re.compile(r"</svg\s*>", re.IGNORECASE)
_NUM_SPLIT = re.compile(r"[\s,]+")
_LENGTH_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*(px)?\s*$")
_DROP_ELEMENTS = {"script", "foreignobject"}
_ANIMATIONS = {"set", "animate", "animatetransform", "animatemotion"}
_SAFE_HREF_PREFIXES = ("#", "data:image/")
# Relative tolerance for "square": a viewBox like 0 0 2048 2047.9 still is.
_SQUARE_TOLERANCE = 1e-3


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _parse(svg: str) -> ET.Element:
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as e:
        raise ValueError(f"not well-formed SVG: {e}") from e
    if _local(root.tag).lower() != "svg":
        raise ValueError(f"root element is <{_local(root.tag)}>, not <svg>")
    # A model often omits xmlns; qualify bare tags so the serialized file is a
    # real SVG document (a browser renders an un-namespaced one as plain XML).
    for el in root.iter():
        if isinstance(el.tag, str) and not el.tag.startswith("{"):
            el.tag = f"{{{SVG_NS}}}{el.tag}"
    return root


def _serialize(root: ET.Element) -> str:
    return ET.tostring(root, encoding="unicode")


def extract(text: str) -> str:
    """The first ``<svg …>…</svg>`` in ``text`` that is well-formed XML.

    Tries each opening tag with each later closing tag, shortest first, so a
    nested ``<svg>`` or a broken first attempt followed by a good one still
    resolves. Raises ``ValueError`` when nothing parses (no closing tag — a
    truncated answer — or malformed XML)."""
    text = text or ""
    ends = [m.end() for m in _END_RE.finditer(text)]
    if not ends:
        raise ValueError("no complete <svg>…</svg> in the model output (truncated?)")
    last_error = "no <svg> element found"
    for start in (m.start() for m in _SVG_RE.finditer(text)):
        for end in ends:
            if end <= start:
                continue
            candidate = text[start:end]
            try:
                _parse(candidate)
            except ValueError as e:
                last_error = str(e)
                continue
            return candidate
    raise ValueError(f"no well-formed <svg> in the model output: {last_error}")


def _numbers(value: str | None) -> list[float] | None:
    if not value:
        return None
    try:
        return [float(v) for v in _NUM_SPLIT.split(value.strip()) if v]
    except ValueError:
        return None


def _length(value: str | None) -> float | None:
    """A unitless or px length; None for %, em, mm… (can't map those)."""
    m = _LENGTH_RE.match(value or "")
    return float(m.group(1)) if m else None


def _square(w: float, h: float) -> bool:
    return w > 0 and h > 0 and abs(w - h) <= _SQUARE_TOLERANCE * max(w, h)


def _fmt(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def crop_to_content(svg: str, box: tuple[int, int, int, int], pad_size: int,
                    orig_size: tuple[int, int]) -> str:
    """Re-frame an SVG drawn on the padded square canvas to the content box.

    ``box`` is ``(x, y, w, h)`` in padded pixels and ``pad_size`` the square's
    side (both from ``imaging.pad_square``). When the root's ``viewBox`` is
    square — or, without one, its width/height are square — the box is mapped
    into viewBox units, becomes the new viewBox, and width/height become
    ``orig_size``. Anything else (a non-square or unparseable frame) is
    returned unchanged: the model didn't draw on our canvas, so the box
    doesn't apply."""
    root = _parse(svg)
    vb = _numbers(root.get("viewBox"))
    if vb is not None:
        if len(vb) != 4 or not _square(vb[2], vb[3]):
            return svg
        min_x, min_y, side = vb[0], vb[1], vb[2]
    else:
        w, h = _length(root.get("width")), _length(root.get("height"))
        if w is None or h is None or not _square(w, h):
            return svg
        min_x, min_y, side = 0.0, 0.0, w
    if pad_size <= 0:
        return svg
    scale = side / pad_size
    x, y, bw, bh = box
    root.set("viewBox", " ".join(_fmt(v) for v in (
        min_x + x * scale, min_y + y * scale, bw * scale, bh * scale)))
    root.set("width", str(int(orig_size[0])))
    root.set("height", str(int(orig_size[1])))
    return _serialize(root)


def _safe_href(value: str) -> bool:
    return value.strip().lower().startswith(_SAFE_HREF_PREFIXES)


def sanitize(svg: str) -> str:
    """Strip what can run code or fetch from the network.

    Drops ``<script>`` and ``<foreignObject>`` elements, every ``on*`` event
    attribute, every ``href``/``xlink:href`` that isn't an in-document
    ``#fragment`` or an inline ``data:image/`` URL, and any animation that
    targets ``href`` (it could swap a safe link for an unsafe one)."""
    root = _parse(svg)
    for parent in list(root.iter()):
        for child in list(parent):
            name = _local(child.tag).lower() if isinstance(child.tag, str) else ""
            if name in _DROP_ELEMENTS or (
                    name in _ANIMATIONS
                    and _local(child.get("attributeName", "")).lower() == "href"):
                parent.remove(child)
    for el in root.iter():
        for key in list(el.attrib):
            name = _local(key).lower()
            if name.startswith("on") or (name == "href" and not _safe_href(el.attrib[key])):
                del el.attrib[key]
    return _serialize(root)


def stats(svg: str) -> dict:
    """``{"elements": n, "text_elements": n}`` — every element (root included)
    and the ``<text>`` ones among them."""
    root = _parse(svg)
    elements = [el for el in root.iter() if isinstance(el.tag, str)]
    texts = sum(1 for el in elements if _local(el.tag).lower() == "text")
    return {"elements": len(elements), "text_elements": texts}
