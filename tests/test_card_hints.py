"""The card's tooltips: every place the table explains on hover has its
sentence, in German and English alike."""

import re
from pathlib import Path

CARD = (
    Path(__file__).parent.parent
    / "custom_components"
    / "tarifwacht"
    / "frontend"
    / "tarifwacht-card.js"
).read_text(encoding="utf-8")


def _hints(lang: str) -> dict[str, str]:
    """The tooltips of one language (TEXT.<lang>.hints)."""
    start = CARD.index(f"\n  {lang}: {{")
    block = CARD[CARD.index("    hints: {\n", start) :]
    block = block[: block.index("\n    },\n")]
    return dict(re.findall(r'^      ([a-z_]+): "(.*)",$', block, re.M))


def test_every_tooltip_exists_in_both_languages() -> None:
    de, en = _hints("de"), _hints("en")
    assert de.keys() == en.keys()
    used = set(re.findall(r'_title\("([a-z_]+)"\)', CARD))
    used |= {"together", "together_with"}
    used |= {f"period_{p}" for p in ("day", "month", "year")}
    assert used <= de.keys(), used - de.keys()
    assert all(de.values()) and all(en.values())
