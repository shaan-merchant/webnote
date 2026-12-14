"""Shapes every reply to fit the 200 x 200 e-paper: plain ASCII, hard length caps."""
import unicodedata
from datetime import datetime

TITLE_MAX = 20
BODY_MAX = 200
ITEM_MAX = 26   # characters per list line at the device's small font
ITEMS_MAX = 5
SCREENS = ("mission", "text", "agenda", "todos", "music", "habits", "week")

_SWAPS = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "..."}


def ascii_clip(text: str, limit: int) -> str:
    for k, v in _SWAPS.items():
        text = text.replace(k, v)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def make(screen: str, title: str, body: str = "", items: list[str] | None = None, **extra) -> dict:
    return {
        "screen": screen if screen in SCREENS else "text",
        "title": ascii_clip(title, TITLE_MAX),
        "body": ascii_clip(body, BODY_MAX),
        "items": [ascii_clip(i, ITEM_MAX) for i in (items or [])][:ITEMS_MAX],
        **extra,
    }


def short_time(iso: str) -> str:
    """'2026-12-02T09:30:00-08:00' -> '9:30a'; a bare date -> 'all day'."""
    if "T" not in iso:
        return "all day"
    t = datetime.fromisoformat(iso)
    hour = t.hour % 12 or 12
    return f"{hour}:{t.minute:02d}{'a' if t.hour < 12 else 'p'}"


DUET_MARK = "* "  # put before to-dos that Claude Duet added, so they stand out on the device


def todo_line(t: dict) -> str:
    """One to-do as a list line: Duet's marked, open ones with their short due date."""
    due = f" ({short_due(t['due'])})" if t.get("due") and not t.get("done") else ""
    mark = DUET_MARK if t.get("source") == "Duet" else ""
    return f"{mark}{t['text']}{due}"


def short_due(iso: str | None) -> str:
    if not iso:
        return ""
    t = datetime.fromisoformat(iso)
    return (t.strftime("%a ") + (short_time(iso) if "T" in iso else "")).strip()
