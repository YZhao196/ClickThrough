"""Your own model credentials, stored locally. BYOK.

This is one person's tool, so it holds one person's key. The design follows from
that rather than from any account system:

- **One file, outside the project**, at ``~/.clickthrough/credentials.json``. Not
  in the repository and not in the trace store, because a key committed by
  accident is a key published, and a key in the runs directory would be copied
  into every report that gets sent to somebody.
- **Written owner-only** where the filesystem has permissions. On Windows the
  file inherits the user profile's ACL, which is the closest equivalent; the
  module says so rather than implying a guarantee it cannot make.
- **Never read back out.** Nothing here returns a key for display. ``fingerprint``
  exists so a settings page can say *which* key is in use without a page or a log
  ever holding the whole thing.
- **The environment still wins.** ``ANTHROPIC_API_KEY`` beats the stored file, so
  a shell that exports one for a single command behaves the way it always has,
  and nothing here quietly overrides an explicit setting.

The file is plain text. That is the honest description of it, it is what every
CLI that does this does, and the alternative — an OS keychain — is a
platform-specific dependency this package does not take.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

ENV_HOME = "CLICKTHROUGH_HOME"
ENV_API_KEY = "ANTHROPIC_API_KEY"
ENV_AUTH_TOKEN = "ANTHROPIC_AUTH_TOKEN"
ENV_BASE_URL = "ANTHROPIC_BASE_URL"

FILE_NAME = "credentials.json"

# What a settings page may show. Six characters is enough to tell two keys apart
# and far too few to reconstruct one.
FINGERPRINT_HEAD = 6
FINGERPRINT_TAIL = 4


@dataclass
class StoredCredentials:
    """What this tool knows about how to reach a model."""

    api_key: str = ""
    base_url: str = ""
    model: str = ""
    effort: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.api_key or os.environ.get(ENV_API_KEY) or os.environ.get(ENV_AUTH_TOKEN))

    @property
    def source(self) -> str:
        """Where the key came from, for a settings page to state plainly."""
        if os.environ.get(ENV_API_KEY):
            return f"{ENV_API_KEY} (the environment)"
        if os.environ.get(ENV_AUTH_TOKEN):
            return f"{ENV_AUTH_TOKEN} (the environment)"
        if self.api_key:
            return str(credentials_path())
        return "not set"

    def fingerprint(self) -> str:
        """A key you can recognise and cannot use."""
        key = self.effective_key
        if not key:
            return "not set"
        if len(key) <= FINGERPRINT_HEAD + FINGERPRINT_TAIL:
            return "…" * 3
        return f"{key[:FINGERPRINT_HEAD]}…{key[-FINGERPRINT_TAIL:]}"

    @property
    def effective_key(self) -> str:
        """The key that will actually be used, environment first."""
        return os.environ.get(ENV_API_KEY) or os.environ.get(ENV_AUTH_TOKEN) or self.api_key

    @property
    def effective_base_url(self) -> str:
        return os.environ.get(ENV_BASE_URL) or self.base_url

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "StoredCredentials":
        return cls(
            api_key=str(data.get("api_key") or ""),
            base_url=str(data.get("base_url") or ""),
            model=str(data.get("model") or ""),
            effort=str(data.get("effort") or ""),
        )


def home() -> Path:
    """Where this tool keeps its own files.

    Overridable so a test — or somebody keeping two configurations apart — can
    point it somewhere else without touching the environment a real user has.
    """
    override = os.environ.get(ENV_HOME)
    return Path(override).expanduser() if override else Path.home() / ".clickthrough"


def credentials_path() -> Path:
    return home() / FILE_NAME


def load() -> StoredCredentials:
    """What is stored, or empty. A missing or unreadable file is not an error."""
    path = credentials_path()
    if not path.is_file():
        return StoredCredentials()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # A corrupt settings file must not stop the tool from starting; the
        # settings page will show it as unconfigured and can be written again.
        return StoredCredentials()
    return StoredCredentials.from_dict(data if isinstance(data, dict) else {})


def save(creds: StoredCredentials) -> Path:
    """Write the credentials, owner-only, creating the directory if needed."""
    directory = home()
    directory.mkdir(parents=True, exist_ok=True)
    _restrict(directory, 0o700)
    path = credentials_path()
    path.write_text(
        json.dumps(creds.to_dict(), indent=2) + "\n", encoding="utf-8"
    )
    _restrict(path, 0o600)
    return path


def clear() -> None:
    """Remove the stored credentials. The environment is untouched."""
    path = credentials_path()
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _restrict(path: Path, mode: int) -> None:
    """Best-effort owner-only.

    POSIX honours this. Windows has no equivalent without ACL plumbing, so the
    file keeps whatever the user profile gives it — which is why the module
    docstring says the file is plain text rather than offering a guarantee the
    platform will not keep.
    """
    if os.name != "posix":
        return
    try:
        path.chmod(mode)
    except OSError:
        pass


def mode_of() -> int | None:
    """The file's permission bits, or None where the platform does not say."""
    try:
        return stat.S_IMODE(credentials_path().stat().st_mode)
    except OSError:
        return None
