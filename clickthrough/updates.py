"""Whether a newer ClickThrough is published on GitHub.

The application is distributed from the repository rather than through an
update service, so the check is a read of the public tags and releases. It is
cached — a local tool should not ask GitHub on every page load — and a failed
check is silent rather than an error the user has to dismiss.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

from . import __version__

REPO = "YZhao196/ClickThrough"
API = f"https://api.github.com/repos/{REPO}"
RELEASES_URL = f"https://github.com/{REPO}/releases"
ENV_SKIP = "CLICKTHROUGH_NO_UPDATE_CHECK"
# A public manifest for a repository that is not public itself:
#   {"latest": "0.3.3", "url": "https://.../ClickThrough-Setup-0.3.3.exe"}
ENV_MANIFEST = "CLICKTHROUGH_UPDATE_URL"

_TIMEOUT = 3.0
_TTL = 6 * 60 * 60
_RETRY_TTL = 15 * 60
_cache: dict[str, Any] = {"at": 0.0, "payload": None}


def _version(text: str) -> tuple[int, int, int]:
    """A comparable (major, minor, patch) from a tag or version string."""
    cleaned = str(text or "").strip().lstrip("vV")
    numbers: list[int] = []
    for part in re.split(r"[.\-+]", cleaned):
        if not part.isdigit():
            break
        numbers.append(int(part))
    while len(numbers) < 3:
        numbers.append(0)
    return (numbers[0], numbers[1], numbers[2])


def _safe_update_url(url: Any) -> str:
    """The update target, or the fixed releases page when it is not https (F-08).

    The URL comes from a manifest or a GitHub response and is put straight into
    a link the interface renders. ``javascript:``, ``data:`` or a plain ``http``
    target is refused and replaced with the releases page, so a malicious
    manifest cannot make the "download update" link execute script in the review
    origin. GitHub is the preferred host by construction (the default and the
    API path both resolve there).
    """
    from urllib.parse import urlsplit

    text = str(url or "").strip()
    if not text:
        return RELEASES_URL
    try:
        parts = urlsplit(text)
    except ValueError:
        return RELEASES_URL
    if parts.scheme.lower() != "https" or not parts.netloc:
        return RELEASES_URL
    return text


def _fetch_json(url: str) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"ClickThrough/{__version__}",
        },
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _latest() -> dict[str, str] | None:
    """The newest published tag, with a download link where a release has one."""
    manifest = os.environ.get(ENV_MANIFEST, "").strip()
    if manifest:
        try:
            data = _fetch_json(manifest)
        except Exception:  # noqa: BLE001
            return None
        if isinstance(data, dict) and (data.get("latest") or data.get("tag")):
            return {
                "tag": str(data.get("latest") or data.get("tag")),
                "url": _safe_update_url(data.get("url") or RELEASES_URL),
            }
        return None

    try:
        release = _fetch_json(API + "/releases/latest")
    except Exception:  # noqa: BLE001 — no releases, offline, or rate-limited
        release = None
    if isinstance(release, dict) and release.get("tag_name"):
        tag = str(release["tag_name"])
        url = str(release.get("html_url") or RELEASES_URL)
        for asset in release.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            if str(asset.get("name") or "").lower().endswith(".exe"):
                url = str(asset.get("browser_download_url") or url)
                break
        return {"tag": tag, "url": _safe_update_url(url)}

    try:
        tags = _fetch_json(API + "/tags?per_page=100")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(tags, list):
        return None
    names = [
        str(item.get("name") or "")
        for item in tags or []
        if isinstance(item, dict) and item.get("name")
    ]
    if not names:
        return None
    return {"tag": max(names, key=_version), "url": RELEASES_URL}


def status(*, now: float | None = None, fetch=None) -> dict[str, Any]:
    """The current version, and whether a newer one is published.

    ``fetch`` exists so the comparison and caching can be tested without a
    network; callers use the default reader.
    """
    if os.environ.get(ENV_SKIP, "").strip().lower() in ("1", "true", "yes"):
        return {
            "current": __version__,
            "latest": "",
            "available": False,
            "url": "",
            "name": "",
        }

    moment = time.monotonic() if now is None else now
    cached = _cache.get("payload")
    if isinstance(cached, dict):
        ttl = _TTL if cached.get("latest") else _RETRY_TTL
        if moment - float(_cache.get("at") or 0.0) < ttl:
            return dict(cached)

    try:
        latest = (fetch or _latest)()
    except Exception:  # noqa: BLE001
        latest = None

    payload: dict[str, Any] = {
        "current": __version__,
        "latest": "",
        "available": False,
        "url": "",
        "name": "",
    }
    if isinstance(latest, dict) and latest.get("tag"):
        name = str(latest["tag"])
        payload.update(
            {
                "latest": name.lstrip("vV"),
                "name": name,
                "available": _version(name) > _version(__version__),
                "url": _safe_update_url(latest.get("url") or RELEASES_URL),
            }
        )
    _cache.update(at=moment, payload=payload)
    return dict(payload)
