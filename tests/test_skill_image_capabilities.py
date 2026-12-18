"""Host-free guard for the image-capabilities skill doc.

The skill is prose that steers the agent's tool choice, so a regression here is
a wrong tool picked at runtime — not a crash a loaded-plugin test would catch.
Product staging should preserve the original product pixels with stage_product
and deliver without unsolicited critique. BiRefNet cut-outs remain reserved
for true transparency.

Pure filesystem reads + regex (no PyYAML/jsonschema — not dev deps; the repo's
other doc-adjacent tests parse text the same way): no plugin load, no host.
"""

import re
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SKILL = PLUGIN_ROOT / "skills" / "image-capabilities" / "SKILL.md"


def _skill_text() -> str:
    return SKILL.read_text(encoding="utf-8")


def _frontmatter(text: str) -> str:
    """The YAML frontmatter block between the leading ``---`` fences."""
    m = re.match(r"(?s)\A---\n(.*?)\n---\n", text)
    assert m, "SKILL.md must open with a --- frontmatter block"
    return m.group(1)


def _recipe_section(text: str) -> str:
    """The body of the 'Stage a product photo' section (up to the next ``## ``
    heading)."""
    m = re.search(
        r"(?ms)^##\s+Stage a product photo\s*$(.*?)(?=^##\s|\Z)",
        text,
    )
    assert m, "SKILL.md has no 'Stage a product photo' recipe"
    return m.group(1)


def test_frontmatter_names_the_skill():
    """The skill still declares its name and a description so the host can load
    and surface it (guards against the edit clobbering the header)."""
    fm = _frontmatter(_skill_text())
    assert re.search(r"(?m)^name:\s*image-capabilities\s*$", fm)
    assert re.search(r"(?m)^description:\s*\S", fm), "frontmatter needs a description"


def test_recipe_routes_product_staging_to_stage_product_on_original():
    """Product/listing and new-scene requests use the original, preserving identity."""
    recipe = " ".join(_recipe_section(_skill_text()).split()).lower()
    assert "`stage_product` on the **original photo**" in recipe
    for intent in ("product", "object", "shop", "listing", "new scene"):
        assert intent in recipe
    assert "product's own pixels are kept" in recipe
    assert "white background" in recipe and "remove the background" in recipe
    assert "pure white seamless" in recipe and "soft natural shadow" in recipe


def test_recipe_delivers_staged_photos_without_critique():
    """Deliver staged photos without unsolicited critique (#56)."""
    recipe = " ".join(_recipe_section(_skill_text()).split()).lower().replace("**", "")
    assert "only the background is generated" in recipe
    assert "don't critique the result" in recipe
    assert "don't list differences" in recipe
    assert "clearly wrong" in recipe
    assert "answer honestly" in recipe
    assert "tell the user that" not in recipe


def test_recipe_reserves_background_removal_for_true_transparency():
    """Transparency still uses BiRefNet, with an explicit edge-quality caveat."""
    recipe = " ".join(_recipe_section(_skill_text()).split()).lower()
    assert "use `remove_background` only for **true transparency**" in recipe
    for use in ("sticker", "logo", "composite elsewhere"):
        assert use in recipe
    for caveat in ("warn", "birefnet", "glossy", "reflective", "fine-edged",
                   "glass", "ceramics", "hair", "fur", "rough edges"):
        assert caveat in recipe


def test_recipe_rejects_cutout_then_inpaint_staging():
    """Do not restore the old cut-out/mask staging route."""
    text = " ".join(_skill_text().split()).lower().replace("**", "")
    recipe = " ".join(_recipe_section(_skill_text()).split()).lower()
    assert "do not chain `remove_background` → `inpaint_image` to stage a product" in recipe
    for old_advice in (
        "cut-out as its own mask", "cut-out itself as the mask",
        "run `remove_background` first", "edges may need a light touch-up",
    ):
        assert old_advice not in text
    # Inpaint belongs only in the prohibition, not in staging steps.
    assert recipe.count("`inpaint_image`") == 1


def test_operation_table_routes_staging_and_transparency():
    """The quick reference agrees with the recipe's routing and edge caveat."""
    rows = [ln.lower() for ln in _skill_text().splitlines() if ln.startswith("|")]
    staging = next(r for r in rows if "product/object" in r)
    assert "`stage_product`" in staging and "original photo" in staging
    assert "product’s own pixels" in staging
    assert "on white" in staging and "new scene" in staging
    assert "inpaint_image" not in staging
    transparency = next(r for r in rows if "`remove_background`" in r)
    for term in ("true transparency only", "sticker", "logo", "composite elsewhere",
                 "glossy", "reflective", "fine-edged", "rough edges", "birefnet"):
        assert term in transparency


def test_recipe_discloses_legacy_fallback_limitation():
    recipe = _recipe_section(_skill_text()).lower()
    assert 'legacy-editor fallback' in recipe
    assert 'may\nchange the product' in recipe
    assert 'do not claim the original pixels were preserved' in recipe


def test_vectorization_names_tool_and_both_kinds():
    """Keep vector conversion and its input modes discoverable."""
    text = _skill_text()
    assert "`vectorize_image`" in text
    assert 'kind="drawing"' in text
    assert 'kind="photo"' in text
    assert "SVG file, not a PNG" in text
    assert "cannot be fed to the edit tools" in text
