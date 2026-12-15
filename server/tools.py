"""Agent tools: notes and to-dos in SQLite, calendar via Google Calendar.

Each tool is a plain function taking the model's input dict plus a per-request
context dict. TOOLS is the schema list sent to Claude; run_tool() dispatches.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import gcal
import notion
import screen

TZ = ZoneInfo(os.getenv("WEBNOTE_TZ", "America/Los_Angeles"))
DB_PATH = os.getenv("WEBNOTE_DB", str(Path(__file__).parent / "webnote.db"))


def now() -> datetime:
    return datetime.now(TZ)


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            action_items TEXT NOT NULL DEFAULT '[]',
            transcript TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS todos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created TEXT NOT NULL,
            text TEXT NOT NULL,
            due TEXT,
            done INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS habits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created TEXT NOT NULL,
            name TEXT NOT NULL,
            archived INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS habit_log (
            habit_id INTEGER NOT NULL,
            day TEXT NOT NULL,              -- local date, YYYY-MM-DD
            PRIMARY KEY (habit_id, day)
        );
        """
    )
    return conn


# ---------- notes ----------

def _note(row) -> dict:
    return {
        "id": row["id"],
        "created": row["created"],
        "title": row["title"],
        "summary": row["summary"],
        "action_items": json.loads(row["action_items"]),
    }


def save_note(inp: dict, ctx: dict) -> dict:
    if notion.notes_enabled():  # notes live in Notion once its Notes database exists
        ctx["note_id"] = notion.add_note(inp["title"], inp["summary"], inp.get("action_items") or [], ctx.get("transcript", ""))
        return {"note_id": ctx["note_id"]}
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO notes (created, title, summary, action_items, transcript) VALUES (?,?,?,?,?)",
            (
                now().isoformat(timespec="seconds"),
                inp["title"],
                inp["summary"],
                json.dumps(inp.get("action_items") or []),
                ctx.get("transcript", ""),
            ),
        )
    ctx["note_id"] = cur.lastrowid
    return {"note_id": cur.lastrowid}


def search_notes(inp: dict, ctx: dict) -> list[dict]:
    words = [w for w in inp["query"].split() if w]
    if not words:
        return []
    if notion.notes_enabled():
        return notion.search_notes(words)
    clause = " AND ".join(
        ["(title LIKE ? OR summary LIKE ? OR action_items LIKE ? OR transcript LIKE ?)"] * len(words)
    )
    params = [f"%{w}%" for w in words for _ in range(4)]
    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM notes WHERE {clause} ORDER BY id DESC LIMIT 8", params
        ).fetchall()
    return [_note(r) for r in rows]


def list_recent_notes(inp: dict, ctx: dict | None = None) -> list[dict]:
    limit = max(1, min(int(inp.get("limit", 5)), 20))
    if notion.notes_enabled():
        return notion.recent_notes(limit)
    with db() as conn:
        rows = conn.execute("SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_note(r) for r in rows]


def note_count() -> int:
    if notion.notes_enabled():
        return notion.note_count()
    with db() as conn:
        return conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]


# ---------- to-dos ----------
# When Notion is set up (see notion.py) it holds the to-dos and these functions pass
# straight through to it; ids are then Notion page ids (text) rather than numbers.
# Without Notion they use the local SQLite table.

def add_todo(inp: dict, ctx: dict | None = None) -> dict:
    due = inp.get("due_iso") or None
    if due:
        datetime.fromisoformat(due)  # raises ValueError on a bad date
    if notion.enabled():
        return notion.add_todo(inp["text"], due)
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO todos (created, text, due) VALUES (?,?,?)",
            (now().isoformat(timespec="seconds"), inp["text"], due),
        )
    return {"todo_id": cur.lastrowid, "text": inp["text"], "due": due}


def list_todos(inp: dict | None = None, ctx: dict | None = None) -> list[dict]:
    include_done = bool((inp or {}).get("include_done", False))
    if notion.enabled():
        return notion.list_todos(include_done)
    where = "" if include_done else "WHERE done = 0"
    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM todos {where} ORDER BY done, due IS NULL, due, id LIMIT 30"
        ).fetchall()
    return [
        {"id": r["id"], "text": r["text"], "due": r["due"], "done": bool(r["done"])} for r in rows
    ]


def todos_done_today() -> list[dict]:
    """To-dos finished today (only known when the to-dos live in Notion)."""
    if notion.enabled():
        return notion.todos_done_on(datetime.now(TZ).date())
    return []


def complete_todo(inp: dict, ctx: dict | None = None) -> dict:
    if notion.enabled():
        notion.set_todo_done(str(inp["todo_id"]), True)
        return {"todo_id": inp["todo_id"], "done": True}
    with db() as conn:
        cur = conn.execute("UPDATE todos SET done = 1 WHERE id = ?", (int(inp["todo_id"]),))
    if cur.rowcount == 0:
        raise ValueError(f"No to-do with id {inp['todo_id']}. Call list_todos to get valid ids.")
    return {"todo_id": int(inp["todo_id"]), "done": True}


def resolve_todo_id(handle: str) -> str:
    """The full to-do id for the device's short id (screen.short_id). Full ids pass through."""
    if not notion.enabled() or len(handle) > 8:
        return handle
    for t in notion._all_todos():
        if screen.short_id(t["id"]) == handle:
            return t["id"]
    raise ValueError(f"No to-do with id {handle}.")


def set_todo_done(todo_id, done: bool) -> None:
    if notion.enabled():
        return notion.set_todo_done(str(todo_id), done)
    todo_id = int(todo_id)
    with db() as conn:
        cur = conn.execute("UPDATE todos SET done = ? WHERE id = ?", (int(done), todo_id))
    if cur.rowcount == 0:
        raise ValueError(f"No to-do with id {todo_id}.")


def delete_todo(todo_id) -> None:
    if notion.enabled():
        return notion.delete_todo(str(todo_id))
    todo_id = int(todo_id)
    with db() as conn:
        cur = conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
    if cur.rowcount == 0:
        raise ValueError(f"No to-do with id {todo_id}.")


# ---------- calendar ----------

def get_calendar_events(inp: dict, ctx: dict | None = None) -> list[dict]:
    start = datetime.fromisoformat(inp["start_iso"])
    end = datetime.fromisoformat(inp["end_iso"])
    if start.tzinfo is None:
        start = start.replace(tzinfo=TZ)
    if end.tzinfo is None:
        end = end.replace(tzinfo=TZ)
    return gcal.list_events(start, end)


# ---------- habits ----------

def _habit_state(day: str) -> list[dict]:
    """Every habit with whether it was done on `day` and its streak."""
    import habits  # habits imports tools, so import it here, not at the top
    back = (habits.today() - datetime.fromisoformat(day).date()).days
    if back < 0:
        raise ValueError("That day has not happened yet.")
    if back > 60:
        raise ValueError("Only the last 60 days can be changed by voice.")
    return [
        {"id": h["id"], "name": h["name"], "done": h["week"][-1 - back] == "1", "streak": h["streak"]}
        for h in habits.recent(back + 1)
    ]


def list_habits(inp: dict | None = None, ctx: dict | None = None) -> dict:
    import habits
    day = (inp or {}).get("day") or habits.today().isoformat()
    return {"day": day, "habits": [{k: h[k] for k in ("name", "done", "streak")} for h in _habit_state(day)]}


def set_habit(inp: dict, ctx: dict | None = None) -> dict:
    import habits
    day = inp.get("day") or habits.today().isoformat()
    want = bool(inp.get("done", True))
    state = _habit_state(day)
    said = " ".join(str(inp["habit"]).lower().split())
    match = [h for h in state if h["name"].lower() == said] or [
        h for h in state if said in h["name"].lower() or h["name"].lower() in said
    ]
    if len(match) != 1:
        names = ", ".join(h["name"] for h in state) or "none"
        raise ValueError(f"No single habit matches '{inp['habit']}'. Habits: {names}.")
    h = match[0]
    if h["done"] != want:
        habits.toggle(h["id"], day)
    after = next(x for x in _habit_state(day) if x["id"] == h["id"])
    return {"habit": h["name"], "day": day, "done": after["done"], "was_already": h["done"] == want,
            "streak": after["streak"]}


def agenda(days: int = 1) -> list[dict]:
    """Events from now until the end of the day `days - 1` days ahead."""
    start = now()
    end = (start + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return gcal.list_events(start, end)


# ---------- schemas + dispatch ----------

TOOLS = [
    {
        "name": "save_note",
        "description": (
            "Save a dictated note. Call this when the user is recording a thought, meeting "
            "recap, or idea rather than asking a question. Things the user must do go in "
            "action_items AND should each be added with add_todo."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Max 20 characters, plain ASCII."},
                "summary": {"type": "string", "description": "2-3 short sentences with the key facts."},
                "action_items": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "summary"],
        },
    },
    {
        "name": "search_notes",
        "description": "Keyword search over saved notes (titles, summaries, action items, transcripts). Every word must match, so use 1-2 distinctive words.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "list_recent_notes",
        "description": "List the most recent notes, newest first.",
        "input_schema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "1-20, default 5."}},
        },
    },
    {
        "name": "add_todo",
        "description": "Add a to-do or reminder. Set due_iso when the user gives a day or time ('remind me Friday', 'by 3pm tomorrow'), resolved against the current time in the user message.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Short imperative, e.g. 'Fix signup form'."},
                "due_iso": {"type": "string", "description": "ISO 8601 local date or datetime, e.g. 2026-12-04 or 2026-12-04T15:00."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "list_todos",
        "description": "List to-dos, soonest due first. Open items only unless include_done is true. Each has a source: WEBNOTE (added on the device or dashboard) or Duet (added by the user's Claude Duet agent).",
        "input_schema": {
            "type": "object",
            "properties": {"include_done": {"type": "boolean"}},
        },
    },
    {
        "name": "complete_todo",
        "description": "Mark a to-do done. Get the id from list_todos first.",
        "input_schema": {
            "type": "object",
            "properties": {"todo_id": {"type": ["integer", "string"]}},
            "required": ["todo_id"],
        },
    },
    {
        "name": "get_calendar_events",
        "description": "Read the user's Google Calendar between two local times. Read-only. For 'today' use now to midnight; for 'tomorrow' use that whole day.",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_iso": {"type": "string", "description": "ISO 8601 local datetime."},
                "end_iso": {"type": "string", "description": "ISO 8601 local datetime."},
            },
            "required": ["start_iso", "end_iso"],
        },
    },
    {
        "name": "list_habits",
        "description": "List the user's daily habits with whether each was done on a day (default today) and its current streak in days.",
        "input_schema": {
            "type": "object",
            "properties": {"day": {"type": "string", "description": "ISO 8601 local date; omit for today."}},
        },
    },
    {
        "name": "set_habit",
        "description": "Tick a habit as done (or untick it with done false) for a day, default today. 'Did my reading', 'check off gym', 'I forgot to journal yesterday' (done false, that day). The habit is matched by name, so pass the name the user said.",
        "input_schema": {
            "type": "object",
            "properties": {
                "habit": {"type": "string", "description": "Habit name, e.g. 'Read'."},
                "done": {"type": "boolean", "description": "true to tick (default), false to untick."},
                "day": {"type": "string", "description": "ISO 8601 local date; omit for today."},
            },
            "required": ["habit"],
        },
    },
]

_HANDLERS = {
    "save_note": save_note,
    "search_notes": search_notes,
    "list_recent_notes": list_recent_notes,
    "add_todo": add_todo,
    "list_todos": list_todos,
    "complete_todo": complete_todo,
    "get_calendar_events": get_calendar_events,
    "list_habits": list_habits,
    "set_habit": set_habit,
}


def run_tool(name: str, inp: dict, ctx: dict) -> tuple[str, bool]:
    """Run one tool. Returns (result text for the model, is_error)."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"Unknown tool: {name}", True
    try:
        return json.dumps(handler(inp, ctx)), False
    except gcal.CalendarNotConnected as e:
        return str(e), True
    except (KeyError, ValueError, TypeError) as e:
        return f"Bad input for {name}: {e}", True
    except Exception as e:  # network, API, sqlite: tell the model so it can tell the user
        return f"{name} failed: {e}", True
