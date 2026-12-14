"""Where the server keeps the files it writes, so it can run in the cloud as well as on a laptop.

On a laptop nothing changes: every file stays beside the code in server/.

In the cloud (Railway), set WEBNOTE_DATA_DIR to a mounted volume, e.g. /data. Then:
  - the token files, the Notion ids and the SQLite database live there, so they survive redeploys;
  - on the first start, each file that is missing there is written from a variable holding its
    contents, so the logins made once on the laptop carry over without a browser on the server:

      GOOGLE_TOKEN_JSON    contents of server/google_token.json
      SPOTIFY_TOKEN_JSON   contents of server/spotify_token.json
      NOTION_IDS_JSON      contents of server/notion_ids.json

    Once the file exists the variable is ignored, because the server refreshes the tokens
    and rewrites the files itself. Print all three with `python railway_env.py` on the laptop.

Must run before the modules that read these paths are imported (app.py does it first).
"""
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("webnote.storage")

# file name -> (path variable the modules read, variable that can hold the contents)
FILES = {
    "google_token.json": ("GOOGLE_TOKEN", "GOOGLE_TOKEN_JSON"),
    "spotify_token.json": ("SPOTIFY_TOKEN", "SPOTIFY_TOKEN_JSON"),
    "notion_ids.json": ("NOTION_IDS", "NOTION_IDS_JSON"),
}


def setup() -> None:
    data = os.getenv("WEBNOTE_DATA_DIR", "").strip()
    if not data:
        return
    root = Path(data)
    root.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("WEBNOTE_DB", str(root / "webnote.db"))
    for name, (path_var, seed_var) in FILES.items():
        path = Path(os.environ.setdefault(path_var, str(root / name)))
        seed = os.getenv(seed_var, "").strip()
        if path.exists() or not seed:
            continue
        try:
            json.loads(seed)
        except ValueError:
            log.error("%s is not valid JSON; %s was not written", seed_var, name)
            continue
        path.write_text(seed)
        log.info("wrote %s from %s", path, seed_var)
