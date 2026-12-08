"""Free, offline stand-in for the Claude agent: fixed keyword rules, no model call.

Selected with WEBNOTE_AGENT=rules in .env. Same input and output as agent.run().

What it understands (anything else is saved as a note):
  "to do ..." / "remind me to ..." / "I need to ..."   add a to-do (today, tomorrow, weekday = due date)
  "what are my to-dos" / "to-do list"                 show open to-dos
  "mark ... done" / "finished ..." / "done with ..."  complete the best-matching to-do
  "calendar" / "agenda" / "schedule" / "meetings"     show today's (or tomorrow's) events
  "show my notes" / "recent notes"                    list recent notes
  "find ..." / "search for ..."                       search notes
"""
import re
from datetime import timedelta

import gcal
import screen
import tools

ADD_TODO = re.compile(
    r"^(?:please )?(?:add (?:a )?(?:to ?do|task|reminder)(?: to)?|to ?do|task|"
    r"remind me(?: to)?|reminder(?: to)?|i (?:need|have) to|don't forget to|do not forget to)\b[ :,]*(.*)$"
)
DONE = re.compile(r"^(?:mark|check off|complete|finished|i finished|done with|i did|i'm done with)\b[ :,]*(.*?)(?: (?:as )?(?:done|complete|completed|finished))?$")
SEARCH = re.compile(r"^(?:find|search(?: my)?(?: notes)?(?: for)?|look up|what did i say about)\b[ :,]*(.*)$")
LIST_TODOS = re.compile(r"(?:what|show|list|read).*\bto ?dos?\b|to ?do list|what do i (?:need|have) to do|my tasks")
LIST_NOTES = re.compile(r"(?:show|list|read|what are).*\bnotes?\b|recent notes|last note")
CALENDAR = re.compile(r"\b(?:calendar|agenda|schedule|meetings?|events?)\b|what's on|what is on")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DUE = re.compile(r"\s*\b(?:(?:by|on|this|due|for) )?(today|tonight|tomorrow|" + "|".join(WEEKDAYS) + r")\b\s*$")
STOP = {"the", "a", "an", "to", "my", "one", "that", "it", "is", "of", "for", "and", "with"}


def _clean(text: str) -> str:
    """'to-do' -> 'to do', drop punctuation Whisper adds. Keeps capitals."""
    text = re.sub(r"to-?do", "to do", text, flags=re.I)
    return " ".join(re.sub(r"[^A-Za-z0-9' ]+", " ", text).split())


def _norm(text: str) -> str:
    return _clean(text).lower()  # same length as _clean(text), so match positions line up


def _sentence(text: str) -> str:
    text = text.strip(" .,")
    return text[:1].upper() + text[1:]


def _split_due(text: str) -> tuple[str, str | None]:
    """'call maya on friday' -> ('call maya', '2026-12-04'). Only a trailing day counts."""
    m = DUE.search(text)
    if not m:
        return text, None
    word, today = m.group(1), tools.now().date()
    if word in ("today", "tonight"):
        day = today
    elif word == "tomorrow":
        day = today + timedelta(days=1)
    else:
        day = today + timedelta(days=(WEEKDAYS.index(word) - today.weekday()) % 7 or 7)
    return text[: m.start()].strip(), day.isoformat()


def _todo_lines(todos: list[dict]) -> list[str]:
    return [f"{t['text']} {('(' + screen.short_due(t['due']) + ')') if t['due'] else ''}".strip() for t in todos]


def _show_todos(title: str = "To-dos") -> dict:
    todos = tools.list_todos()
    body = f"{len(todos)} open" + (f", top {screen.ITEMS_MAX} shown" if len(todos) > screen.ITEMS_MAX else "")
    return screen.make("todos", title, body, _todo_lines(todos))


def run(transcript: str) -> dict:
    transcript = transcript.strip()
    text = _norm(transcript)
    if not text:
        return screen.make("text", "No audio", "Did not catch that. Hold TALK and try again.", transcript="")
    out = _route(transcript, text)
    out.setdefault("transcript", transcript)
    out.setdefault("note_id", None)
    return out


def _route(transcript: str, text: str) -> dict:
    # Questions first, so "what are my to dos" is not added as a to-do called "what are my".
    if LIST_TODOS.search(text):
        return _show_todos()

    if m := ADD_TODO.match(text):
        task, due = _split_due(m.group(1))
        if not task:
            return screen.make("text", "To-do", "Heard 'to do' but no task. Try again.")
        start = m.start(1)
        spoken = _clean(transcript)[start : start + len(task)]  # as spoken, capitals intact
        tools.add_todo({"text": _sentence(spoken), "due_iso": due})
        return _show_todos("To-do added")

    if (m := DONE.match(text)) and m.group(1):
        words = set(m.group(1).split()) - STOP
        best, score = None, 0
        for t in tools.list_todos():
            hit = len(words & set(_norm(t["text"]).split()))
            if hit > score:
                best, score = t, hit
        if not best:
            return screen.make("text", "Not found", f"No open to-do matches '{m.group(1)}'.")
        tools.complete_todo({"todo_id": best["id"]})
        return screen.make("todos", "Done", f"Completed: {best['text']}", _todo_lines(tools.list_todos()))

    if CALENDAR.search(text):
        tomorrow = "tomorrow" in text
        try:
            if tomorrow:
                start = (tools.now() + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                events = gcal.list_events(start, start + timedelta(days=1))
            else:
                events = tools.agenda(1)
        except gcal.CalendarNotConnected as e:
            return screen.make("text", "Calendar", str(e))
        except Exception:
            return screen.make("text", "Calendar", "Could not reach Google Calendar.")
        lines = [f"{screen.short_time(e['start'])} {e['title']}" for e in events]
        body = f"{len(events)} events" if events else "Nothing scheduled."
        return screen.make("agenda", "Tomorrow" if tomorrow else "Today", body, lines)

    if (m := SEARCH.match(text)) and m.group(1):
        words = [w for w in m.group(1).split() if w not in STOP][:2]
        found = tools.search_notes({"query": " ".join(words)}, {})
        if not found:
            return screen.make("text", "No match", f"No notes mention '{' '.join(words)}'.")
        return screen.make("text", found[0]["title"], found[0]["summary"], [n["title"] for n in found[1:]])

    if LIST_NOTES.search(text):
        notes = tools.list_recent_notes({"limit": screen.ITEMS_MAX})
        return screen.make("text", "Notes", f"{tools.note_count()} saved", [n["title"] for n in notes])

    # Anything else is a note. No summarising without a model: keep the words as spoken.
    ctx = {"transcript": transcript, "note_id": None}
    title = screen.ascii_clip(_sentence(" ".join(transcript.split()[:4])), screen.TITLE_MAX)
    tools.save_note({"title": title, "summary": transcript}, ctx)
    return screen.make("mission", title, transcript, note_id=ctx["note_id"])
