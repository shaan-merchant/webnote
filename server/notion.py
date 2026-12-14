"""To-dos and habits stored in Notion, so they can be edited from Notion's own apps.

Two databases, created by `python notion.py setup` inside a page shared with the integration:

  Tasks   Name (title) | Done (checkbox) | Due (date) | Done on (date, added on first tick)
          | Source (select: WEBNOTE or Duet; empty counts as WEBNOTE)
  Habits  Name (title, the date as text) | Date (date) | one checkbox column per habit

A habit is simply a checkbox column of the Habits database: add a column in Notion and it
appears here. One row per day; a row is created the first time a habit is ticked that day.

The key is NOTION_API_KEY in .env. The database ids are kept in notion_ids.json (gitignored).
"""
import json
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
IDS_PATH = Path(os.getenv("NOTION_IDS", Path(__file__).parent / "notion_ids.json"))
SOURCE = "Source"  # select column of Tasks: who added the to-do (WEBNOTE, or Claude Duet via Notion)
DONE_ON = "Done on"  # date column of Tasks: the day a to-do was ticked from the device or dashboard
CACHE_S = 15       # reads are reused for this long, so screen fetches do not each wait on Notion
HISTORY_DAYS = 400  # how far back habit rows are read (bounds the longest streak shown)

_cache: dict[str, tuple[float, object]] = {}


class NotionError(Exception):
    pass


def _ids() -> dict:
    return json.loads(IDS_PATH.read_text()) if IDS_PATH.exists() else {}


def enabled() -> bool:
    return bool(os.getenv("NOTION_API_KEY", "").strip()) and {"tasks", "habits"} <= _ids().keys()


def _call(method: str, path: str, body: dict | None = None) -> dict:
    key = os.getenv("NOTION_API_KEY", "").strip()
    if not key:
        raise NotionError("NOTION_API_KEY is not set in .env")
    r = requests.request(
        method,
        API + path,
        json=body,
        timeout=20,
        headers={"Authorization": f"Bearer {key}", "Notion-Version": VERSION},
    )
    if r.status_code >= 400:
        try:
            msg = r.json().get("message", r.text)
        except ValueError:
            msg = r.text
        raise NotionError(f"Notion {r.status_code}: {msg[:200]}")
    return r.json()


def _query(db_id: str, body: dict) -> list[dict]:
    """All rows matching `body`, following Notion's 100-row pages."""
    rows, cursor = [], None
    while True:
        page = _call("POST", f"/databases/{db_id}/query", {**body, "page_size": 100, **({"start_cursor": cursor} if cursor else {})})
        rows += page["results"]
        if not page.get("has_more"):
            return rows
        cursor = page["next_cursor"]


def _cached(name: str, fn):
    hit = _cache.get(name)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    value = fn()
    _cache[name] = (time.time(), value)
    return value


def _text(prop: dict) -> str:
    return "".join(t["plain_text"] for t in prop.get("title", []))


def _title(text: str) -> dict:
    return {"title": [{"text": {"content": text}}]}


# ---------- to-dos ----------

def _due_out(prop: dict | None) -> str | None:
    """Notion date -> the plain local form the rest of the server uses."""
    start = ((prop or {}).get("date") or {}).get("start")
    if not start or "T" not in start:
        return start
    import tools  # local import: tools imports this module

    return datetime.fromisoformat(start).astimezone(tools.TZ).replace(tzinfo=None).isoformat(timespec="minutes")


def _due_in(due: str | None) -> dict:
    if not due:
        return {"date": None}
    if "T" not in due:
        return {"date": {"start": due}}
    import tools

    return {"date": {"start": datetime.fromisoformat(due).replace(tzinfo=None).isoformat(), "time_zone": str(tools.TZ)}}


def _all_todos() -> list[dict]:
    def load():
        rows = _query(_ids()["tasks"], {})
        out = [
            {
                "id": r["id"],
                "text": _text(r["properties"]["Name"]) or "(untitled)",
                "due": _due_out(r["properties"].get("Due")),
                "done": bool(r["properties"].get("Done", {}).get("checkbox")),
                "source": ((r["properties"].get(SOURCE) or {}).get("select") or {}).get("name") or "WEBNOTE",
                "done_on": (((r["properties"].get(DONE_ON) or {}).get("date") or {}).get("start") or "")[:10],
                "edited": r["last_edited_time"],
                "created": r["created_time"],
            }
            for r in rows
        ]
        out.sort(key=lambda t: (t["done"], t["due"] is None, t["due"] or "", t["created"]))
        return out

    return _cached("todos", load)


def list_todos(include_done: bool = False) -> list[dict]:
    todos = [{k: t[k] for k in ("id", "text", "due", "done", "source")} for t in _all_todos()]
    if include_done:  # open ones first, then the most recently created done ones
        return [t for t in todos if not t["done"]] + [t for t in todos if t["done"]][-15:]
    return [t for t in todos if not t["done"]]


def todos_done_on(day: date) -> list[dict]:
    """To-dos finished on `day`, oldest first. A to-do ticked in Notion itself has no
    "Done on" date; it counts for the day it was last edited."""
    import tools

    def finished(t: dict) -> str:
        if t["done_on"]:
            return t["done_on"]
        return datetime.fromisoformat(t["edited"].replace("Z", "+00:00")).astimezone(tools.TZ).date().isoformat()

    hits = [t for t in _all_todos() if t["done"] and finished(t) == day.isoformat()]
    hits.sort(key=lambda t: t["edited"])
    return [{k: t[k] for k in ("id", "text", "due", "done", "source")} for t in hits]


def add_todo(text: str, due: str | None) -> dict:
    _ensure_source()
    page = _call(
        "POST",
        "/pages",
        {
            "parent": {"database_id": _ids()["tasks"]},
            "properties": {
                "Name": _title(text),
                "Done": {"checkbox": False},
                "Due": _due_in(due),
                SOURCE: {"select": {"name": "WEBNOTE"}},
            },
        },
    )
    _cache.pop("todos", None)
    return {"todo_id": page["id"], "text": text, "due": due}


_has_done_on = False
_has_source = False


def _ensure_source() -> None:
    """Adds the "Source" select column to the Tasks database the first time it is needed."""
    global _has_source
    if _has_source:
        return
    db_id = _ids()["tasks"]
    if SOURCE not in _call("GET", f"/databases/{db_id}")["properties"]:
        options = [{"name": "WEBNOTE", "color": "blue"}, {"name": "Duet", "color": "purple"}]
        _call("PATCH", f"/databases/{db_id}", {"properties": {SOURCE: {"select": {"options": options}}}})
    _has_source = True


def _ensure_done_on() -> None:
    """Adds the "Done on" date column to the Tasks database the first time it is needed."""
    global _has_done_on
    if _has_done_on:
        return
    db_id = _ids()["tasks"]
    if DONE_ON not in _call("GET", f"/databases/{db_id}")["properties"]:
        _call("PATCH", f"/databases/{db_id}", {"properties": {DONE_ON: {"date": {}}}})
    _has_done_on = True


def set_todo_done(todo_id: str, done: bool) -> None:
    import tools

    _ensure_done_on()
    when = {"date": {"start": datetime.now(tools.TZ).date().isoformat()}} if done else {"date": None}
    _call("PATCH", f"/pages/{todo_id}", {"properties": {"Done": {"checkbox": done}, DONE_ON: when}})
    _cache.pop("todos", None)


def delete_todo(todo_id: str) -> None:
    """Moves the row to Notion's trash, where it can be restored."""
    _call("PATCH", f"/pages/{todo_id}", {"archived": True})
    _cache.pop("todos", None)


# ---------- habits ----------

def _habit_names() -> list[str]:
    def load():
        props = _call("GET", f"/databases/{_ids()['habits']}")["properties"]
        return [name for name, p in props.items() if p["type"] == "checkbox"]

    return sorted(_cached("habit_names", load), key=str.lower)


def _habit_rows() -> dict[str, dict]:
    """day (YYYY-MM-DD) -> {"id": page id, "done": set of habit names ticked that day}."""
    def load():
        since = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
        rows = _query(_ids()["habits"], {"filter": {"property": "Date", "date": {"on_or_after": since}}})
        out: dict[str, dict] = {}
        for r in rows:
            day = ((r["properties"].get("Date") or {}).get("date") or {}).get("start", "")[:10]
            if not day:
                continue
            done = {n for n, p in r["properties"].items() if p["type"] == "checkbox" and p["checkbox"]}
            if day in out:  # two rows for one day (made by hand in Notion): count either
                out[day]["done"] |= done
            else:
                out[day] = {"id": r["id"], "done": done}
        return out

    return _cached("habit_rows", load)


def habits_overview(year: int, month: int, today: date) -> list[dict]:
    rows = _habit_rows()
    prefix = f"{year:04d}-{month:02d}-"
    out = []
    for name in _habit_names():
        done = {day for day, r in rows.items() if name in r["done"]}
        d = today if today.isoformat() in done else today - timedelta(days=1)
        streak = 0
        while d.isoformat() in done:
            streak += 1
            d -= timedelta(days=1)
        out.append(
            {
                "id": name,
                "name": name,
                "days": sorted(int(day[8:]) for day in done if day.startswith(prefix)),
                "streak": streak,
                "total": len(done),
            }
        )
    return out


def habits_done_days() -> list[dict]:
    """Every habit with the full set of days it was done: [{"id", "name", "done": {day, ...}}]."""
    rows = _habit_rows()
    return [{"id": n, "name": n, "done": {day for day, r in rows.items() if n in r["done"]}} for n in _habit_names()]


def toggle_habit(name: str, day: str) -> bool:
    if name not in _habit_names():
        raise ValueError(f"No habit called {name}.")
    row = _habit_rows().get(day)
    now_done = not (row and name in row["done"])
    if row:
        _call("PATCH", f"/pages/{row['id']}", {"properties": {name: {"checkbox": now_done}}})
    else:
        _call(
            "POST",
            "/pages",
            {
                "parent": {"database_id": _ids()["habits"]},
                "properties": {"Name": _title(day), "Date": {"date": {"start": day}}, name: {"checkbox": True}},
            },
        )
    _cache.pop("habit_rows", None)
    return now_done


_row_lock = threading.Lock()
_row_ensured = ""  # the day whose row is known to exist


def ensure_day_row(day: str) -> bool:
    """Makes sure the Habits database has a row for `day` (YYYY-MM-DD), so the day shows as a
    card in Notion's calendar view and can be ticked there. Returns True if it created one."""
    global _row_ensured
    if _row_ensured == day:
        return False
    with _row_lock:
        if _row_ensured == day:
            return False
        _cache.pop("habit_rows", None)  # look at Notion itself, not a remembered copy
        created = day not in _habit_rows()
        if created:
            _call("POST", "/pages", {
                "parent": {"database_id": _ids()["habits"]},
                "properties": {"Name": _title(day), "Date": {"date": {"start": day}}},
            })
            _cache.pop("habit_rows", None)
        _row_ensured = day
        return created


def add_habit(name: str) -> dict:
    if name.lower() in (n.lower() for n in _habit_names()) or name in ("Name", "Date"):
        raise ValueError(f"There is already a column called {name}.")
    _call("PATCH", f"/databases/{_ids()['habits']}", {"properties": {name: {"checkbox": {}}}})
    _cache.pop("habit_names", None)
    return {"id": name, "name": name}


# ---------- notes ----------
# A third database, made by `python notion.py notes`:
#   Notes   Name (title) | Date (date) | Summary (text) | Action items (text, one per line)
# The words as spoken go in the page body.

def notes_enabled() -> bool:
    return bool(os.getenv("NOTION_API_KEY", "").strip()) and "notes" in _ids()


def _rich(text: str) -> dict:
    return {"rich_text": [{"text": {"content": text[:1900]}}] if text else []}


def _plain(prop: dict | None) -> str:
    return "".join(t["plain_text"] for t in (prop or {}).get("rich_text", []))


def _note_out(r: dict) -> dict:
    p = r["properties"]
    return {
        "id": r["id"],
        "created": ((p.get("Date") or {}).get("date") or {}).get("start") or r["created_time"],
        "title": _text(p["Name"]) or "(untitled)",
        "summary": _plain(p.get("Summary")),
        "action_items": [a for a in _plain(p.get("Action items")).split("\n") if a],
    }


def add_note(title: str, summary: str, action_items: list[str], transcript: str) -> str:
    """Adds a note and returns its page id."""
    import tools

    body = [{"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": transcript[i:i + 1900]}}]}}
            for i in range(0, len(transcript), 1900)]
    if body:
        body.insert(0, {"object": "block", "type": "heading_3", "heading_3": {"rich_text": [{"text": {"content": "As spoken"}}]}})
    page = _call("POST", "/pages", {
        "parent": {"database_id": _ids()["notes"]},
        "properties": {
            "Name": _title(title),
            "Date": {"date": {"start": datetime.now(tools.TZ).replace(tzinfo=None).isoformat(timespec="minutes"), "time_zone": str(tools.TZ)}},
            "Summary": _rich(summary),
            "Action items": _rich("\n".join(action_items)),
        },
        "children": body[:90],
    })
    _cache.pop("note_count", None)
    return page["id"]


def recent_notes(limit: int) -> list[dict]:
    page = _call("POST", f"/databases/{_ids()['notes']}/query",
                 {"sorts": [{"property": "Date", "direction": "descending"}], "page_size": limit})
    return [_note_out(r) for r in page["results"]]


def search_notes(words: list[str]) -> list[dict]:
    """Notes where every word appears in the title, summary or action items, newest first."""
    each = [{"or": [{"property": "Name", "title": {"contains": w}},
                    {"property": "Summary", "rich_text": {"contains": w}},
                    {"property": "Action items", "rich_text": {"contains": w}}]} for w in words]
    page = _call("POST", f"/databases/{_ids()['notes']}/query",
                 {"filter": {"and": each}, "sorts": [{"property": "Date", "direction": "descending"}], "page_size": 8})
    return [_note_out(r) for r in page["results"]]


def note_count() -> int:
    return _cached("note_count", lambda: len(_query(_ids()["notes"], {})))


def setup_notes() -> None:
    """Creates the Notes database beside Tasks and Habits. Does nothing if it already exists."""
    ids = _ids()
    if "notes" in ids:
        print("Notes database already set up.")
        return
    if "tasks" not in ids:
        sys.exit("Run `python notion.py setup` first.")
    parent = _call("GET", f"/databases/{ids['tasks']}")["parent"]
    if parent.get("type") != "page_id":
        sys.exit("The Tasks database is not inside a page, so there is nowhere to put Notes.")
    db = _call("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": parent["page_id"]},
        "title": [{"type": "text", "text": {"content": "Notes"}}],
        "properties": {"Name": {"title": {}}, "Date": {"date": {}}, "Summary": {"rich_text": {}}, "Action items": {"rich_text": {}}},
    })
    ids["notes"] = db["id"]
    IDS_PATH.write_text(json.dumps(ids, indent=2))
    print("Created the Notes database.")


# ---------- one-time setup ----------

def setup() -> None:
    """Creates the two databases inside the page shared with the integration, then copies
    the server's existing to-dos and habits into them. Safe to run again: it does nothing
    once notion_ids.json exists."""
    if {"tasks", "habits"} <= _ids().keys():
        print("Already set up:", IDS_PATH.name)
        return
    pages = [o for o in _call("POST", "/search", {"filter": {"property": "object", "value": "page"}})["results"]
             if o["parent"]["type"] in ("workspace", "page_id")]
    if not pages:
        sys.exit("No page is shared with the integration. In Notion: open a page, ... menu, Connections, add it.")
    named = [p for p in pages if any(_text(v).strip().lower() == "webnote" for v in p["properties"].values() if v["type"] == "title")]
    parent = (named or pages)[0]
    print("Using page", parent["id"])

    def make(title: str, props: dict) -> str:
        db = _call("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": parent["id"]},
            "title": [{"type": "text", "text": {"content": title}}],
            "properties": props,
        })
        return db["id"]

    import habits as local_habits
    import tools

    with tools.db() as conn:
        old_todos = conn.execute("SELECT text, due, done FROM todos ORDER BY id").fetchall()
        old_habits = conn.execute("SELECT id, name FROM habits WHERE archived = 0 ORDER BY id").fetchall()
        old_log = conn.execute("SELECT habit_id, day FROM habit_log ORDER BY day").fetchall()
    names = [h["name"] for h in old_habits] or ["Gym", "Read"]

    ids = {
        "tasks": make("Tasks", {
            "Name": {"title": {}}, "Done": {"checkbox": {}}, "Due": {"date": {}},
            SOURCE: {"select": {"options": [{"name": "WEBNOTE", "color": "blue"}, {"name": "Duet", "color": "purple"}]}},
        }),
        "habits": make("Habits", {"Name": {"title": {}}, "Date": {"date": {}}, **{n: {"checkbox": {}} for n in names}}),
    }
    IDS_PATH.write_text(json.dumps(ids, indent=2))
    print("Created Tasks and Habits.")

    for t in old_todos:
        _call("POST", "/pages", {"parent": {"database_id": ids["tasks"]}, "properties": {
            "Name": _title(t["text"]), "Done": {"checkbox": bool(t["done"])}, "Due": _due_in(t["due"])}})
    by_id = {h["id"]: h["name"] for h in old_habits}
    days: dict[str, set[str]] = {}
    for r in old_log:
        if r["habit_id"] in by_id:
            days.setdefault(r["day"], set()).add(by_id[r["habit_id"]])
    for day, done in days.items():
        _call("POST", "/pages", {"parent": {"database_id": ids["habits"]}, "properties": {
            "Name": _title(day), "Date": {"date": {"start": day}}, **{n: {"checkbox": True} for n in done}}})
    print(f"Copied {len(old_todos)} to-dos and {len(days)} habit days. Today is {local_habits.today()}.")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).parent / ".env")
    if sys.argv[1:] == ["setup"]:
        setup()
    elif sys.argv[1:] == ["notes"]:
        setup_notes()
    else:
        print("enabled:", enabled())
        if enabled():
            print("to-dos:", list_todos(True))
            print("habits:", _habit_names())
