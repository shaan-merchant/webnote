"""Spotify "now playing" for the music screen. Read-only.

One-time setup (free):
  1. developer.spotify.com/dashboard -> Create app. Any name. Redirect URI must be exactly
     http://127.0.0.1:8888/callback   and tick "Web API".
  2. Copy the app's Client ID into server/.env as SPOTIFY_CLIENT_ID=...
     (No client secret is needed: this uses the PKCE sign-in flow.)
  3. Run `python spotify.py` once. A browser opens; approve. The token lands in
     server/spotify_token.json (gitignored).
"""
import base64
import hashlib
import io
import json
import os
import secrets
import time
import urllib.parse
from pathlib import Path

import requests
from PIL import Image, ImageEnhance, ImageOps

HERE = Path(__file__).parent
TOKEN = Path(os.getenv("SPOTIFY_TOKEN", HERE / "spotify_token.json"))
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPE = "user-read-currently-playing"
ART_SIZE = 160  # pixels; the device draws the cover at 160 x 160

_art_cache: dict[str, str] = {}


class NotConnected(Exception):
    pass


def _client_id() -> str:
    cid = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    if not cid:
        raise NotConnected("Spotify is not set up. Add SPOTIFY_CLIENT_ID to .env on the server.")
    return cid


def _save(tok: dict, old: dict | None = None) -> dict:
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
    if "refresh_token" not in tok and old:  # Spotify does not always send a new one
        tok["refresh_token"] = old["refresh_token"]
    TOKEN.write_text(json.dumps(tok))
    return tok


def _access_token() -> str:
    cid = _client_id()
    if not TOKEN.exists():
        raise NotConnected("Spotify is not connected. Run `python spotify.py` on the server once.")
    tok = json.loads(TOKEN.read_text())
    if time.time() >= tok.get("expires_at", 0):
        r = requests.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": cid},
            timeout=10,
        )
        if r.status_code in (400, 401):
            raise NotConnected("Spotify sign-in expired. Run `python spotify.py` on the server again.")
        r.raise_for_status()
        tok = _save(r.json(), tok)
    return tok["access_token"]


def now_playing() -> dict | None:
    """The current track or episode, or None if nothing is loaded in a player."""
    r = requests.get(
        "https://api.spotify.com/v1/me/player/currently-playing",
        params={"additional_types": "episode"},
        headers={"Authorization": f"Bearer {_access_token()}"},
        timeout=10,
    )
    if r.status_code == 204:
        return None
    r.raise_for_status()
    data = r.json()
    item = data.get("item")
    if not item:
        return None
    if item.get("type") == "episode":
        artist, images = (item.get("show") or {}).get("name", ""), item.get("images") or []
    else:
        artist = ", ".join(a["name"] for a in item.get("artists", []))
        images = (item.get("album") or {}).get("images") or []
    # Images come largest first; the ~300 px one is plenty for a 160 px screen area.
    art_url = (images[1] if len(images) > 1 else images[0])["url"] if images else None
    return {"track": item.get("name", ""), "artist": artist, "art_url": art_url, "playing": bool(data.get("is_playing"))}


def to_bits(im: Image.Image) -> bytes:
    """Any picture -> 160 x 160, 1 bit per pixel (1 = black), dithered for e-paper."""
    grey = ImageOps.fit(im.convert("L"), (ART_SIZE, ART_SIZE), Image.LANCZOS)
    grey = ImageEnhance.Contrast(ImageOps.autocontrast(grey, cutoff=1)).enhance(1.2)
    bw = grey.convert("1")  # Floyd-Steinberg dithering
    return ImageOps.invert(bw.convert("L")).convert("1").tobytes()  # PIL packs 1 = white; flip it


def art_b64(url: str | None) -> str:
    """Cover art as base64 of the 1-bit bitmap. Empty string if there is no art."""
    if not url:
        return ""
    if url not in _art_cache:
        r = requests.get(url, timeout=10)
        r.raise_for_status()
        _art_cache.clear()  # only the current cover is worth keeping
        _art_cache[url] = base64.b64encode(to_bits(Image.open(io.BytesIO(r.content)))).decode()
    return _art_cache[url]


def login() -> None:
    """One-time browser sign-in (authorization code with PKCE). Stores the token file."""
    import http.server
    import webbrowser

    cid = _client_id()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"WEBNOTE: Spotify sign-in received. You can close this tab.")

        def log_message(self, *a):
            pass

    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(
        {"client_id": cid, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPE,
         "state": state, "code_challenge_method": "S256", "code_challenge": challenge}
    )
    server = http.server.HTTPServer(("127.0.0.1", 8888), Handler)
    print("Opening the Spotify sign-in page. If no browser opens, visit:\n" + url, flush=True)
    webbrowser.open(url)
    while "code" not in result and "error" not in result:
        server.handle_request()
    server.server_close()
    if "error" in result:
        raise SystemExit(f"Spotify sign-in was not approved: {result['error']}")
    r = requests.post(
        "https://accounts.spotify.com/api/token",
        data={"grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT,
              "client_id": cid, "code_verifier": verifier},
        timeout=10,
    )
    r.raise_for_status()
    _save(r.json())


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(HERE / ".env")
    login()
    np = now_playing()
    print("Connected.", f"Now playing: {np['track']} - {np['artist']}" if np else "Nothing is playing right now.")
