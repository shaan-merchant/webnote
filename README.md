# WEBNOTE

A keychain-sized voice assistant with an e-paper screen. Hold the button, say "what's on my
calendar today?" or "check off my reading habit", and a few seconds later the answer appears
on the 1.54" screen and is read aloud through the built-in speaker.

![All screens](firmware/art/screens/all_screens.png)

## What it does

- **Voice questions and commands.** Hold BOOT and speak. The board records, uploads the audio,
  and gets back a screen to draw and a spoken reply to play. It can add to-dos with due dates
  ("remind me Friday to fix the form"), tick off to-dos and habits, answer calendar
  questions, and save dictated notes with their action items.
- **Glanceable home screen.** The current or next event with a countdown and progress bar,
  later events, time, date and battery. A spider on a thread lowers as the hour passes.
- **To-dos, calendar and habits.** A to-do list you can tick from the device, a seven-day
  calendar, and a month calendar per habit with streaks.
- **Built for a small battery.** On battery, the board deep-sleeps between minute updates
  with Wi-Fi off and redraws from screens cached in RTC memory. It joins Wi-Fi only every few
  hours, or when you speak. From midnight to 7 am it shows a night face instead.

| Home | Voice reply | Habit | Week |
|---|---|---|---|
| ![](firmware/art/screens/home_now.png) | ![](firmware/art/screens/voice_reply_text.png) | ![](firmware/art/screens/habit_read.png) | ![](firmware/art/screens/calendar_week.png) |

## How it works

```
 ESP32-S3 board                         Server (FastAPI, on a laptop)
 ---------------                        -----------------------------
 hold BOOT -> record 16 kHz mic  --->   faster-whisper (speech to text)
                                          |
                                        Claude agent: tool-use loop over
                                          notes / to-dos / habits (Notion)
                                          calendar (Google Calendar)
                                          |  structured JSON: screen + speech
                                        Piper TTS (local, 16 kHz WAV)
 draw screen JSON on e-paper     <---     |
 play WAV through ES8311 + amp   <---   GET /v1/say/<id>
```

- **The device only draws.** All logic and every third-party account live on the server.
  The board fetches ready-made screens as small JSON documents (screen type, title, body,
  items), so new features rarely need a firmware change.
- **The agent** (`server/agent.py`, `server/tools.py`) is a manual tool-use loop on the
  Anthropic Messages API. Its final answer is constrained by a JSON schema to exactly what
  the 200x200 screen can show, plus a sentence written for the ear. A free keyword-matching
  mode (`server/rules.py`) works without an API key.
- **Speech** is local in both directions: faster-whisper for transcription, Piper for the
  reply voice, resampled to the codec's 16 kHz.
- **Notion is the database.** To-dos, habits (one checkbox column per habit) and notes, so
  they can also be edited from Notion's own apps. A browser dashboard at `/` shows the same
  data. Without Notion it falls back to SQLite.

## Hardware

- Waveshare ESP32-S3 e-Paper 1.54" (V2): 200x200 SSD1681 e-paper, 8 MB PSRAM
- ES8311 audio codec with an analog microphone and a speaker amplifier, over I2S
- Two buttons (BOOT and PWR), LiPo battery
- Pin map in [`firmware/src/config.h`](firmware/src/config.h)

## Some problems solved along the way

- **Slow uploads (3 KB/s).** The board's small TCP writes were held back by Nagle's
  algorithm while Windows delayed its ACKs. Turning on `TCP_NODELAY` took an 80 KB recording
  from 23 s to under 1 s.
- **Hiding the connection setup.** The upload connection is opened in a background task
  while you are still speaking, so it is ready when you let go of the button.
- **Pixel-accurate mock-ups without the hardware.** [`firmware/tools/mock_screen.py`](firmware/tools/mock_screen.py)
  ports the firmware's draw functions and Adafruit GFX's line, circle, triangle and font
  routines to Python, reading the real font files. Every screen image in this README comes
  from it.
- **Fast local speech.** Piper ran 10x slower inside the server than on its own, because
  its ONNX session competed with Whisper for threads. Capping it at 4 threads fixed that.

## Layout

```
firmware/
  firmware.ino, src/main.cpp   the device (Arduino core for ESP32, GxEPD2, ArduinoJson)
  src/config.h                 pins and tunables
  src/secrets.h.example        copy to secrets.h: Wi-Fi, server URL, device token
  tools/                       image/audio converters and the screen mock-up renderer
  art/screens/                 rendered mock-ups of every screen
server/
  app.py                       FastAPI app: device API (/v1/...) and dashboard
  agent.py, tools.py, rules.py voice-request handling
  stt.py, tts.py               speech in and out
  notion.py, gcal.py, habits.py  data sources
  .env.example                 copy to .env: API keys and settings
```

## Running it

**Server** (Python 3.11+):

```
cd server
python -m venv ~/.webnote/venv
~/.webnote/venv/Scripts/pip install -r requirements.txt   # bin/pip on macOS/Linux
cp .env.example .env    # then fill in the device token and, optionally, API keys
python -m piper.download_voices --download-dir ~/.webnote/piper en_US-lessac-medium
~/.webnote/venv/Scripts/python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

`server/start_server.ps1 -Watch` starts it hidden on Windows and restarts it if it stops.

**Firmware:** copy `firmware/src/secrets.h.example` to `secrets.h` and fill it in, then build
with the Arduino IDE or `arduino-cli` (board: ESP32S3 Dev Module, PSRAM: OPI), or with
PlatformIO using `platformio.ini`. On Windows, `firmware/flash.ps1` (right-click, Run with
PowerShell) pulls the latest code, builds and flashes in one step. Optional images and the boot sound are generated with
the scripts in `firmware/tools/` and are not included.

## Running in the cloud (Railway)

The same server runs on [Railway](https://railway.com), so no laptop has to stay on. The
`server/Dockerfile` bakes in the Whisper and Piper models; `server/storage.py` keeps the
files the server writes on a volume.

1. Do the logins once on the laptop as above (`python gcal.py`, `python spotify.py`,
   `python notion.py setup`), then run `python railway_env.py` there. It prints three
   variables that carry those logins over. Keep the output private.
2. On Railway: New Project, Deploy from GitHub repo. In the service's Settings, set
   **Root Directory** to `/server` (Railway then builds `server/Dockerfile`), and under
   Deploy set the **Healthcheck Path** to `/health`.
3. Add a **Volume** to the service, mounted at `/data`.
4. Under **Variables**, add `WEBNOTE_DATA_DIR=/data`, `WEBNOTE_DEVICE_TOKEN`,
   `ANTHROPIC_API_KEY`, `NOTION_API_KEY`, `WEBNOTE_TZ`, `WEBNOTE_DASH_PASSWORD`, any other
   settings from `.env`, and the three lines from step 1.
5. Under **Networking**, Generate Domain. Check `https://<domain>/health` shows `{"ok":true}`.
6. Put that https address in `SERVER_URL` in `firmware/src/secrets.h` and flash the board.

Give the service about 2 GB of memory: Whisper and Piper stay loaded.

## Wireless updates

Every push that changes the firmware is built by GitHub Actions
([`.github/workflows/firmware.yml`](.github/workflows/firmware.yml)) and published as a
release `fw-<number>`. The board asks the server for the newest one every six hours (when the
battery is above 50% or it is on USB), downloads it, checks its MD5 and restarts into it. A
version that cannot reach the server within three restarts is rolled back.

These builds contain no secrets or personal pictures: a build made on the computer copies
`secrets.h` into the board's NVS and the pictures and boot sound into LittleFS, and the
wireless builds read them from there. So the first time, flash once over USB.

## Status

A personal project in daily use. Known issues:

- Battery life is shorter than the design should allow (about 9 hours measured); the
  suspect is the panel's power rail staying on between updates.
- On some routers the board's 2.4 GHz link drops for a few seconds at a time, which slows
  the voice requests that hit those gaps.
- A few layout glitches show up in the mock-ups: long words wrap mid-word, and long event
  titles are cut short.
