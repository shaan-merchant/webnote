"""Prints the variables that carry this laptop's logins to the cloud server (see storage.py).

    python railway_env.py

Paste the output into the service's Raw Editor under Variables on Railway. It contains
login tokens: do not commit it, paste it into chats, or share it.
"""
import json
from pathlib import Path

HERE = Path(__file__).parent

for name, var in [
    ("google_token.json", "GOOGLE_TOKEN_JSON"),
    ("spotify_token.json", "SPOTIFY_TOKEN_JSON"),
    ("notion_ids.json", "NOTION_IDS_JSON"),
]:
    path = HERE / name
    if path.exists():
        print(f"{var}='{json.dumps(json.loads(path.read_text()), separators=(',', ':'))}'")
    else:
        print(f"# {name} not found, skipped {var}")
