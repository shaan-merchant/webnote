"""Read-only Google Calendar access.

One-time setup (free, no paid service):
  1. console.cloud.google.com -> new project -> enable "Google Calendar API".
  2. OAuth consent screen: External, add yourself as a test user.
  3. Credentials -> Create OAuth client ID -> Desktop app -> download the JSON
     and save it as server/google_credentials.json.
  4. Run `python gcal.py` once. A browser opens; approve read-only access.
     The token lands in server/google_token.json (gitignored).
"""
import os
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
CREDENTIALS = Path(os.getenv("GOOGLE_CREDENTIALS", HERE / "google_credentials.json"))
TOKEN = Path(os.getenv("GOOGLE_TOKEN", HERE / "google_token.json"))
CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")
SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]

_service = None


class CalendarNotConnected(Exception):
    pass


def _get_service(interactive: bool = False):
    global _service
    if _service is not None:
        return _service
    if not interactive and not TOKEN.exists():
        raise CalendarNotConnected(
            "Google Calendar is not connected. Run `python gcal.py` on the server once."
        )
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN.write_text(creds.to_json())
    if not creds or not creds.valid:
        if not interactive:
            raise CalendarNotConnected(
                "Google Calendar is not connected. Run `python gcal.py` on the server once."
            )
        if not CREDENTIALS.exists():
            raise SystemExit(f"Missing {CREDENTIALS}. See the setup steps at the top of gcal.py.")
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES).run_local_server(port=0)
        TOKEN.write_text(creds.to_json())
    _service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    return _service


def list_events(start: datetime, end: datetime, max_results: int = 15) -> list[dict]:
    """Events overlapping [start, end). Datetimes must be timezone-aware."""
    resp = (
        _get_service()
        .events()
        .list(
            calendarId=CALENDAR_ID,
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=max_results,
        )
        .execute()
    )
    events = []
    for e in resp.get("items", []):
        s, en = e.get("start", {}), e.get("end", {})
        events.append(
            {
                "title": e.get("summary", "(no title)"),
                "start": s.get("dateTime") or s.get("date"),
                "end": en.get("dateTime") or en.get("date"),
                "all_day": "date" in s,
                "location": e.get("location", ""),
            }
        )
    return events


if __name__ == "__main__":
    from datetime import timedelta, timezone

    _get_service(interactive=True)
    t = datetime.now(timezone.utc)
    print("Connected. Next 24 hours:")
    for ev in list_events(t, t + timedelta(days=1)):
        print(" ", ev["start"], ev["title"])
