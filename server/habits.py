"""Habits: a name, plus one row in habit_log for each day it was done.

When Notion is set up (see notion.py) it holds the habits instead, and a habit's id is its
name (the checkbox column in the Habits database)."""
from datetime import date, timedelta

import notion
import tools

NAME_MAX = 40


def today() -> date:
    return tools.now().date()


def add(name: str) -> dict:
    name = " ".join(name.split())[:NAME_MAX]
    if not name:
        raise ValueError("A habit needs a name.")
    if notion.enabled():
        return notion.add_habit(name)
    with tools.db() as conn:
        cur = conn.execute(
            "INSERT INTO habits (created, name) VALUES (?,?)",
            (tools.now().isoformat(timespec="seconds"), name),
        )
    return {"id": cur.lastrowid, "name": name}


def remove(habit_id) -> None:
    """Hides the habit. Its history stays in the database."""
    if notion.enabled():
        # Deleting a Notion column erases every tick in it, so that is left to be done by hand.
        raise ValueError("To remove a habit, delete its column in the Habits database in Notion.")
    habit_id = int(habit_id)
    with tools.db() as conn:
        cur = conn.execute("UPDATE habits SET archived = 1 WHERE id = ? AND archived = 0", (habit_id,))
    if cur.rowcount == 0:
        raise ValueError(f"No habit with id {habit_id}.")


def toggle(habit_id, day: str) -> bool:
    """Flips one day between done and not done. Returns the new state."""
    d = date.fromisoformat(day)  # raises ValueError on a bad date
    if d > today():
        raise ValueError("That day has not happened yet.")
    if notion.enabled():
        return notion.toggle_habit(str(habit_id), d.isoformat())
    habit_id = int(habit_id)
    with tools.db() as conn:
        if not conn.execute("SELECT 1 FROM habits WHERE id = ? AND archived = 0", (habit_id,)).fetchone():
            raise ValueError(f"No habit with id {habit_id}.")
        cur = conn.execute("DELETE FROM habit_log WHERE habit_id = ? AND day = ?", (habit_id, d.isoformat()))
        if cur.rowcount:
            return False
        conn.execute("INSERT INTO habit_log (habit_id, day) VALUES (?,?)", (habit_id, d.isoformat()))
    return True


def _streak(done: set[str]) -> int:
    """Days in a row up to today. Today not being done yet does not break it."""
    d = today()
    if d.isoformat() not in done:
        d -= timedelta(days=1)
    n = 0
    while d.isoformat() in done:
        n += 1
        d -= timedelta(days=1)
    return n


def recent(days: int = 7) -> list[dict]:
    """For the device: each habit with its last `days` days as a string of 0s and 1s
    (oldest first, today last) and its streak."""
    if notion.enabled():
        all_done = notion.habits_done_days()
    else:
        with tools.db() as conn:
            all_done = [
                {"id": h["id"], "name": h["name"],
                 "done": {r["day"] for r in conn.execute("SELECT day FROM habit_log WHERE habit_id = ?", (h["id"],))}}
                for h in conn.execute("SELECT id, name FROM habits WHERE archived = 0 ORDER BY id").fetchall()
            ]
    window = [(today() - timedelta(days=k)).isoformat() for k in range(days - 1, -1, -1)]
    return [
        {"id": h["id"], "name": h["name"], "week": "".join("1" if d in h["done"] else "0" for d in window),
         "streak": _streak(h["done"])}
        for h in all_done
    ]


def overview(year: int, month: int) -> list[dict]:
    """Every habit with the days of that month it was done, its streak and its total."""
    first = date(year, month, 1)
    if notion.enabled():
        return notion.habits_overview(year, month, today())
    after = (first + timedelta(days=32)).replace(day=1)
    out = []
    with tools.db() as conn:
        for h in conn.execute("SELECT id, name FROM habits WHERE archived = 0 ORDER BY id").fetchall():
            done = {r["day"] for r in conn.execute("SELECT day FROM habit_log WHERE habit_id = ?", (h["id"],))}
            out.append(
                {
                    "id": h["id"],
                    "name": h["name"],
                    "days": sorted(int(d[8:]) for d in done if first.isoformat() <= d < after.isoformat()),
                    "streak": _streak(done),
                    "total": len(done),
                }
            )
    return out
