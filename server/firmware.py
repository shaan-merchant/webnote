"""Wireless firmware updates: the newest firmware GitHub has built, for the device.

.github/workflows/firmware.yml builds the firmware on every push that changes it and
publishes it as a release tagged fw-<number> with the file webnote.bin. These builds hold no
secrets or personal pictures (the device keeps those in its own flash), so they are public.

The device asks /v1/firmware for the newest version number, size and MD5, and downloads
/v1/firmware.bin through this server, so it only ever talks to one https host. The release
list is read at most every 10 minutes; the file is downloaded once per version and kept in
memory.

Settings: WEBNOTE_FW_REPO (default shaan-merchant/webnote), WEBNOTE_OTA=0 turns updates off,
GITHUB_TOKEN (optional) for a higher GitHub API rate limit.
"""
import hashlib
import logging
import os
import threading
import time

import requests

log = logging.getLogger("webnote.firmware")

REPO = os.getenv("WEBNOTE_FW_REPO", "shaan-merchant/webnote")
ENABLED = os.getenv("WEBNOTE_OTA", "1") != "0"
ASSET = "webnote.bin"
CHECK_S = 600

_lock = threading.Lock()
_checked = 0.0
_latest: dict | None = None  # {"version", "url", "size"} of the newest release
_bin: tuple[int, bytes, str] | None = None  # (version, bytes, md5)


def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json"}
    if os.getenv("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return h


def _newest() -> dict | None:
    global _checked, _latest
    if time.time() - _checked < CHECK_S:
        return _latest
    _checked = time.time()
    try:
        r = requests.get(f"https://api.github.com/repos/{REPO}/releases", params={"per_page": 30},
                         headers=_headers(), timeout=10)
        r.raise_for_status()
        best = None
        for rel in r.json():
            tag = rel.get("tag_name", "")
            if not tag.startswith("fw-") or not tag[3:].isdigit() or rel.get("draft"):
                continue
            for a in rel.get("assets", []):
                if a["name"] == ASSET and (best is None or int(tag[3:]) > best["version"]):
                    best = {"version": int(tag[3:]), "url": a["browser_download_url"], "size": a["size"]}
        _latest = best
    except Exception as e:  # GitHub unreachable: keep what was known
        log.error("firmware: release list failed: %s", e)
    return _latest


def latest() -> dict:
    """{"version", "size", "md5"} of the newest build, or {"version": 0} when there is none."""
    global _bin
    if not ENABLED:
        return {"version": 0}
    with _lock:
        rel = _newest()
        if not rel:
            return {"version": 0}
        if not _bin or _bin[0] != rel["version"]:
            r = requests.get(rel["url"], timeout=60)
            r.raise_for_status()
            _bin = (rel["version"], r.content, hashlib.md5(r.content).hexdigest())
            log.info("firmware: v%d downloaded, %d bytes", rel["version"], len(r.content))
        return {"version": _bin[0], "size": len(_bin[1]), "md5": _bin[2]}


def image() -> bytes | None:
    latest()
    return _bin[1] if _bin else None
