"""Short labels for to-dos, so each shows in full on the device's to-do screen, in two lines.

The full name stays in Notion; only the device shows the short form. Labels are made by
Claude once per distinct name, in the background, and kept in the server's SQLite database,
so screen fetches never wait for the API. Until a label exists the full name is shown
(cut to fit). Names that already fit are used as they are.
"""
import json
import logging
import threading

import screen
import tools

log = logging.getLogger("webnote.shorten")

MAX = 34  # longer names get a shorter wording; with " (Wed)" after it, about two lines on the device

SCHEMA = {
    "type": "object",
    "properties": {"labels": {"type": "array", "items": {"type": "string"}}},
    "required": ["labels"],
    "additionalProperties": False,
}

PROMPT = f"""Shorten each to-do below to at most {MAX} characters for a tiny e-paper screen.
Keep the meaning and any names, numbers or dates. Start with the verb. Telegram style: drop
articles and filler, use common abbreviations (w/, re:, mtg, Qs). Plain ASCII, no emoji, no
trailing period. If one is already short enough, return it unchanged.
Return one label per to-do, in the same order.

"""

_lock = threading.Lock()
_running = False


def _table():
    with tools.db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS short_labels (text TEXT PRIMARY KEY, label TEXT NOT NULL)")


def labels(texts: list[str]) -> dict[str, str]:
    """Known short labels for `texts`. Starts making the missing ones in the background."""
    long = [t for t in dict.fromkeys(texts) if len(t) > MAX]
    if not long:
        return {}
    _table()
    with tools.db() as conn:
        marks = ",".join("?" * len(long))
        known = dict(conn.execute(f"SELECT text, label FROM short_labels WHERE text IN ({marks})", long).fetchall())
    missing = [t for t in long if t not in known]
    if missing:
        _start(missing)
    return known


def _start(missing: list[str]) -> None:
    global _running
    import agent  # local import: agent imports tools, which the server imports first

    if agent.MODE != "claude":
        return
    with _lock:
        if _running:
            return
        _running = True

    def run():
        global _running
        try:
            listing = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(missing))
            resp = agent.client().messages.create(
                model=agent.MODEL,
                max_tokens=2000,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
                messages=[{"role": "user", "content": PROMPT + listing}],
            )
            out = json.loads(next(b.text for b in resp.content if b.type == "text"))["labels"]
            if len(out) != len(missing):
                log.warning("got %d labels for %d to-dos; skipped", len(out), len(missing))
                return
            rows = [(t, screen.ascii_clip(s, screen.TODO_ITEM_MAX)) for t, s in zip(missing, out) if s.strip()]
            with tools.db() as conn:
                conn.executemany("INSERT OR REPLACE INTO short_labels (text, label) VALUES (?, ?)", rows)
            log.info("shortened %d to-dos", len(rows))
        except Exception as e:  # no key, offline, bad reply: the full names keep showing
            log.error("shortening failed: %s", e)
        finally:
            with _lock:
                _running = False

    threading.Thread(target=run, daemon=True).start()
