"""WEBNOTE server. Run from this folder:  uvicorn app:app --host 0.0.0.0 --port 8000"""
import hmac
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # before importing modules that read env

import storage  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
storage.setup()  # cloud: point the data files at the volume; also before those imports

import base64  # noqa: E402
import ipaddress  # noqa: E402

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import agent  # noqa: E402
import firmware  # noqa: E402
import gcal  # noqa: E402
import habits  # noqa: E402
import notion  # noqa: E402
import screen  # noqa: E402
import shorten  # noqa: E402
import spotify  # noqa: E402
import stt  # noqa: E402
import tools  # noqa: E402
import tts  # noqa: E402

log = logging.getLogger("webnote")

MAX_AUDIO_BYTES = 4 * 1024 * 1024  # 60 s of 16 kHz mono 16-bit is about 1.9 MB

app = FastAPI(title="WEBNOTE")
tts.warm_up()
stt.warm_up()


def device(
    x_device_token: str = Header(default=""),
    x_battery_mv: str = Header(default=""),
    x_usb_host: str = Header(default=""),
    x_boot: str = Header(default=""),
):
    expected = os.getenv("WEBNOTE_DEVICE_TOKEN", "")
    if not expected:
        raise HTTPException(503, "WEBNOTE_DEVICE_TOKEN is not set on the server")
    if not hmac.compare_digest(x_device_token.encode(), expected.encode()):
        raise HTTPException(401, "bad device token")
    if x_battery_mv.isdigit():
        log.info("device battery: %s mV, usb host: %s, boot: %s", x_battery_mv, x_usb_host or "?", x_boot[:100] or "?")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/v1/firmware", dependencies=[Depends(device)])
def firmware_latest():
    """The newest firmware build (see firmware.py). version 0 means none."""
    try:
        return firmware.latest()
    except Exception as e:
        log.error("firmware: %s", e)
        return {"version": 0}


@app.get("/v1/firmware.bin", dependencies=[Depends(device)])
def firmware_image():
    data = firmware.image()
    if data is None:
        raise HTTPException(404, "no firmware build")
    log.info("firmware: sending %d bytes to the device", len(data))
    return Response(data, media_type="application/octet-stream")


@app.post("/v1/ask", dependencies=[Depends(device)])
async def ask(request: Request):
    """Body: a WAV recording. Returns the screen JSON."""
    t_up = time.time()
    wav = await request.body()
    log.info("voice upload: %d bytes in %.2f s", len(wav), time.time() - t_up)
    if not wav:
        raise HTTPException(400, "empty body")
    if len(wav) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "recording too long")
    t0 = time.time()
    try:
        transcript = await run_in_threadpool(stt.transcribe, wav)
    except Exception as e:  # not a WAV, or the speech model failed: tell the device on its screen
        log.error("speech to text failed: %s", e)
        return screen.make("text", "Voice", "Could not read the recording.")
    log.info("voice (%s): %d bytes, heard in %.1f s: %s", request.headers.get("x-voice", "?")[:40], len(wav), time.time() - t0, transcript)
    reply = await run_in_threadpool(agent.run, transcript)
    return await run_in_threadpool(tts.attach, reply)


class AskText(BaseModel):
    text: str


@app.post("/v1/ask_text", dependencies=[Depends(device)])
def ask_text(body: AskText):
    """Same as /v1/ask but skips speech to text. For testing the agent with curl."""
    return tts.attach(agent.run(body.text))


@app.get("/v1/say/{clip_id}", dependencies=[Depends(device)])
def say(clip_id: str):
    """The spoken reply for the last /v1/ask, as a 16 kHz 16-bit mono WAV."""
    wav = tts.clip(clip_id)
    if wav is None:
        raise HTTPException(404, "no such clip (they expire after a few minutes)")
    return Response(wav, media_type="audio/wav")


# The endpoints below feed the device's own screens directly, with no model call,
# so cycling screens with the PWR button is fast and free.

@app.get("/v1/notes", dependencies=[Depends(device)])
def notes(limit: int = 5):
    return {"count": tools.note_count(), "notes": tools.list_recent_notes({"limit": limit})}


@app.get("/v1/todos", dependencies=[Depends(device)])
def todos():
    # Open to-dos first, then what was finished today, crossed off (the device can untick
    # them). The device pages through the list with BOOT; each to-do may take two lines.
    # Kept compact for the device's sleep memory: "ids" holds each line's short id, and the
    # last "done" lines are the finished ones.
    open_items = tools.list_todos()[: screen.TODOS_OPEN_MAX]
    done_today = tools.todos_done_today()[::-1][: screen.TODOS_DONE_MAX]  # latest finished first
    shown = open_items + done_today
    short = shorten.labels([t["text"] for t in shown])
    lines = [screen.todo_line(t, short.get(t["text"])) for t in shown]
    body = "" if shown else "Nothing open. Hold BOOT on the clock to add one."
    return screen.make(
        "todos", "To-dos", body, lines, item_max=screen.TODO_ITEM_MAX, items_max=len(lines),
        ids=[screen.short_id(t["id"]) for t in shown], done=len(done_today),
    )


@app.post("/v1/todos/{todo_id}/done", dependencies=[Depends(device)])
def todo_done(todo_id: str, undo: int = 0):
    try:
        todo_id = tools.resolve_todo_id(todo_id)
        tools.set_todo_done(todo_id, not undo)
        return {"todo_id": todo_id, "done": not undo}
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/v1/agenda", dependencies=[Depends(device)])
def agenda(days: int = 1):
    try:
        events = tools.agenda(max(1, min(days, 7)))
    except gcal.CalendarNotConnected as e:
        return screen.make("text", "Calendar", str(e))
    except Exception as e:
        log.error("calendar: %s", e)
        return screen.make("text", "Calendar", "Could not reach Google Calendar.")
    lines = [f"{screen.short_time(e['start'])} {e['title']}" for e in events]
    body = "Nothing left today." if not events else f"{len(events)} coming up"
    return screen.make("agenda", "Today" if days == 1 else f"Next {days} days", body, lines)


DEVICE_HABITS = 4  # rows that fit on the device's screen


def ensure_habit_row() -> None:
    """Creates today's row in the Notion Habits database if it is missing, so every day has
    a card to tick in Notion's calendar view. Failures are logged and tried again later."""
    if not notion.enabled():
        return
    try:
        day = habits.today().isoformat()
        if notion.ensure_day_row(day):
            log.info("habits: created the row for %s", day)
    except Exception as e:
        log.error("habits: could not create today's row: %s", e)


def _daily_row_loop() -> None:
    while True:  # every half hour, so a new day gets its row soon after midnight
        ensure_habit_row()
        time.sleep(1800)


threading.Thread(target=_daily_row_loop, daemon=True).start()


def habits_screen() -> dict:
    """Habits for the device: up to four, each with the days of this month it was done and
    its streak. The device shows one habit per page as a month calendar. `first` is the
    weekday of the 1st (0 = Monday), `dim` the days in the month, `today` the day number."""
    import calendar

    today = habits.today()
    try:
        hs = habits.overview(today.year, today.month)[:DEVICE_HABITS]
    except Exception as e:
        log.error("habits: %s", e)
        return screen.make("text", "Habits", "Could not read the habits.")
    if not hs:
        return screen.make("text", "Habits", "No habits yet. Add one in Notion or on the dashboard.")
    first, dim = calendar.monthrange(today.year, today.month)
    rows = [{"n": screen.ascii_clip(h["name"], 24), "s": h["streak"], "d": h["days"]} for h in hs]
    return screen.make("habits", "Habits", month=today.strftime("%b"), first=first, dim=dim, today=today.day, habits=rows)


@app.get("/v1/habits", dependencies=[Depends(device)])
def device_habits():
    return habits_screen()


@app.post("/v1/habits/toggle", dependencies=[Depends(device)])
def device_habit_toggle(i: int):
    """Flips today for the i-th habit on the device's screen and returns the new screen."""
    today = habits.today()
    hs = habits.overview(today.year, today.month)[:DEVICE_HABITS]
    if not 0 <= i < len(hs):
        raise HTTPException(404, "no such habit")
    habits.toggle(hs[i]["id"], today.isoformat())
    return habits_screen()


@app.get("/v1/week", dependencies=[Depends(device)])
def week():
    """The next seven days for the device's calendar screen: one row per day with its first
    event (timed ones first) and how many more there are. Today lists only what is left."""
    start = tools.now()
    day0 = start.date()
    try:
        events = gcal.list_events(start, (start + timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0), 80)
    except gcal.CalendarNotConnected as e:
        return screen.make("text", "Calendar", str(e))
    except Exception as e:
        log.error("calendar (week): %s", e)
        return screen.make("text", "Calendar", "Could not reach Google Calendar.")
    days = []
    for k in range(7):
        d = day0 + timedelta(days=k)
        todays = [e for e in events if (e["start"] or "")[:10] == d.isoformat()]
        todays.sort(key=lambda e: e["all_day"])  # timed events before all-day ones
        if not todays:
            text = "Free day" if k == 0 else "-"
        else:
            e = todays[0]
            text = e["title"] if e["all_day"] else f"{screen.short_time(e['start'])[:-1]} {e['title']}"
        days.append({"d": d.strftime("%a"), "s": screen.ascii_clip(text, 22), "n": max(0, len(todays) - 1)})
    last = day0 + timedelta(days=6)
    span = f"{day0.strftime('%b')} {day0.day}-{last.day}" if last.month == day0.month else f"{day0.month}/{day0.day}-{last.month}/{last.day}"
    return screen.make("week", "This week", range=span, days=days)


@app.get("/v1/next", dependencies=[Depends(device)])
def next_events():
    """Timed events from now to the end of tomorrow, for the device's home screen.

    `t` and `e` are the start and end as Unix seconds and `s` is the title, so the device can
    work out what is on now and what is next by itself between fetches. `ok` false means the
    calendar could not be read and the device keeps its old list.
    """
    try:
        events = tools.agenda(2)
    except Exception as e:
        log.error("calendar (next): %s", e)
        return {"ok": False, "events": []}
    out = []
    for e in events:
        if e["all_day"] or "T" not in (e["start"] or ""):
            continue
        t = int(datetime.fromisoformat(e["start"]).timestamp())
        end = int(datetime.fromisoformat(e["end"]).timestamp()) if "T" in (e.get("end") or "") else t + 1800
        out.append({"t": t, "e": end, "s": screen.ascii_clip(e["title"], 23)})
    return {"ok": True, "events": out[:6]}


@app.get("/v1/music", dependencies=[Depends(device)])
def music():
    """What Spotify is playing, with the cover as a 160 x 160 1-bit bitmap (base64 in `art`).

    The reply must not change while the same track plays (no progress or clock in it),
    because the device redraws whenever the reply text changes.
    """
    try:
        np = spotify.now_playing()
        if not np:
            return screen.make("text", "Music", "Nothing playing on Spotify.", playing=False)
        art = spotify.art_b64(np["art_url"])
    except spotify.NotConnected as e:
        return screen.make("text", "Music", str(e), playing=False)
    except Exception as e:
        log.error("spotify: %s", e)
        return screen.make("text", "Music", "Could not reach Spotify.", playing=False)
    return screen.make("music", np["track"], np["artist"], art=art, playing=np["playing"])


# ---------- dashboard (the web page for phone and laptop) ----------
# With WEBNOTE_DASH_PASSWORD set, the page asks for that password (any user name) from
# everyone. Without it, the page only answers the laptop itself and the home network, and
# in the cloud, where every visitor arrives through the host's proxy, it is switched off.

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
IN_CLOUD = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("WEBNOTE_PUBLIC"))


def dash_guard(request: Request):
    password = os.getenv("WEBNOTE_DASH_PASSWORD", "")
    if password:
        given = ""
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                given = base64.b64decode(auth[6:]).decode().partition(":")[2]
            except ValueError:
                pass
        if not hmac.compare_digest(given.encode(), password.encode()):
            raise HTTPException(401, "password needed", headers={"WWW-Authenticate": 'Basic realm="WEBNOTE"'})
        return
    if IN_CLOUD:
        raise HTTPException(403, "dashboard is off: set WEBNOTE_DASH_PASSWORD on the server to use it")
    lan_only(request)


def lan_only(request: Request):
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        raise HTTPException(403, "dashboard is only available on the home network")
    # 100.64.0.0/10 is where Tailscale puts devices; only ones signed in to the owner's own
    # Tailscale network can reach the server on such an address.
    if not (ip.is_loopback or ip.is_private or ip in TAILSCALE_NET):
        raise HTTPException(403, "dashboard is only available on the home network")


dash = APIRouter(dependencies=[Depends(dash_guard)])


def _bad(e: Exception):
    raise HTTPException(400, str(e))


@dash.get("/", include_in_schema=False)
def dashboard_page():
    return FileResponse(Path(__file__).parent / "static" / "dashboard.html", headers={"Cache-Control": "no-cache"})


@dash.get("/api/state")
def dash_state(month: str = ""):
    """Everything the page shows. `month` is YYYY-MM; the current month if left out."""
    today = habits.today()
    try:
        year, mon = (int(x) for x in month.split("-")) if month else (today.year, today.month)
        hs = habits.overview(year, mon)
    except ValueError:
        raise HTTPException(400, "month must look like 2026-12")
    todos = tools.list_todos({"include_done": True})
    return {"today": today.isoformat(), "month": f"{year:04d}-{mon:02d}", "todos": todos, "habits": hs}


class NewTodo(BaseModel):
    text: str
    due: str | None = None


@dash.post("/api/todos")
def dash_add_todo(body: NewTodo):
    text = " ".join(body.text.split())[:120]
    if not text:
        raise HTTPException(400, "A to-do needs some text.")
    try:
        return tools.add_todo({"text": text, "due_iso": body.due or None})
    except ValueError as e:
        _bad(e)


class Done(BaseModel):
    done: bool


@dash.post("/api/todos/{todo_id}/done")
def dash_todo_done(todo_id: str, body: Done):
    try:
        tools.set_todo_done(todo_id, body.done)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@dash.delete("/api/todos/{todo_id}")
def dash_delete_todo(todo_id: str):
    try:
        tools.delete_todo(todo_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


class NewHabit(BaseModel):
    name: str


@dash.post("/api/habits")
def dash_add_habit(body: NewHabit):
    try:
        return habits.add(body.name)
    except ValueError as e:
        _bad(e)


@dash.delete("/api/habits/{habit_id:path}")  # :path, since a name can hold "/"
def dash_remove_habit(habit_id: str):
    try:
        habits.remove(habit_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


class Day(BaseModel):
    day: str  # YYYY-MM-DD


@dash.post("/api/habits/{habit_id:path}/toggle")
def dash_toggle_habit(habit_id: str, body: Day):
    try:
        return {"done": habits.toggle(habit_id, body.day)}
    except ValueError as e:
        _bad(e)


@app.exception_handler(notion.NotionError)
def notion_failed(request: Request, exc: notion.NotionError):
    log.error("notion: %s", exc)
    return JSONResponse({"detail": str(exc)}, status_code=502)


app.include_router(dash)


QUOTES = [
    "Small notes today, big moves tomorrow.",
    "Write it down before it swings away.",
    "One clear task beats ten vague plans.",
    "Catch the idea first. Polish it later.",
    "Every mission starts with a single line.",
]


@app.get("/v1/quote", dependencies=[Depends(device)])
def quote():
    path = Path(__file__).parent / "quotes.txt"
    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else QUOTES
    return {"quote": screen.ascii_clip(lines[tools.now().timetuple().tm_yday % len(lines)], 90)}
