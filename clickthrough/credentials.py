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

**At rest the key is protected wherever the platform offers a store this package
can reach without a dependency.** On Windows that is DPAPI
(`CryptProtectData`), encryption tied to your own account and needing nothing
installed. On macOS it is the login keychain, through the `security` command; on
Linux it is your keyring, through `secret-tool` from libsecret. Where that tool
is absent — libsecret is not part of a default Linux install — the key is
written as plain text and the module says so, because a fallback that posed as
encryption would be worse than one that admits it is not. The module names which
protection is in force rather than implying one, and a file written by an
earlier version still loads.

The protection is at rest only. It does not defend against anything running as
you — the honest scope of every OS keychain too — and it is why the file is
still written owner-only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

ENV_HOME = "CLICKTHROUGH_HOME"
ENV_API_KEY = "ANTHROPIC_API_KEY"
ENV_AUTH_TOKEN = "ANTHROPIC_AUTH_TOKEN"
ENV_BASE_URL = "ANTHROPIC_BASE_URL"

FILE_NAME = "credentials.json"
APP_FILE_NAME = "app-credentials.json"

# What a settings page may show. Six characters is enough to tell two keys apart
# and far too few to reconstruct one.
FINGERPRINT_HEAD = 6
FINGERPRINT_TAIL = 4


@dataclass
class StoredCredentials:
    """What this tool knows about how to reach a model.

    ``keys`` holds one key per provider. ``api_key`` is the active provider's
    key, kept so the file and every caller written before providers existed
    keep working: a file with only ``api_key`` loads, and a file this version
    writes still carries that field for the active provider.
    """

    api_key: str = ""
    base_url: str = ""
    model: str = ""
    effort: str = ""
    provider: str = ""
    keys: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.keys is None:
            self.keys = {}
        if self.provider and self.api_key and self.provider not in self.keys:
            self.keys[self.provider] = self.api_key

    def active_provider(self) -> str:
        """The provider in effect: environment, then stored, then Anthropic."""
        return (
            os.environ.get("CLICKTHROUGH_PROVIDER") or self.provider or "anthropic"
        ).strip().lower()

    def key_for(self, provider: str | None = None) -> str:
        """The stored key for a provider, falling back to the legacy field."""
        name = (provider or self.active_provider()).strip().lower()
        return self.keys.get(name) or (
            self.api_key
            if name in ("anthropic", "") or not self.provider
            else ""
        )

    @property
    def configured(self) -> bool:
        from .model.providers import DEFAULT_PROVIDER, get

        name = self.active_provider()
        try:
            spec = get(name)
        except ValueError:
            spec = None
        if spec is not None and spec.local:
            return True
        return bool(
            self.effective_key
            or os.environ.get(ENV_API_KEY)
            or os.environ.get(ENV_AUTH_TOKEN)
        )

    @property
    def source(self) -> str:
        """Where the key came from, for a settings page to state plainly."""
        from .model.providers import get

        name = self.active_provider()
        try:
            spec = get(name)
        except ValueError:
            spec = None
        universal = os.environ.get("CLICKTHROUGH_API_KEY")
        if universal:
            return "CLICKTHROUGH_API_KEY (the environment)"
        if spec and os.environ.get(spec.env_key):
            return f"{spec.env_key} (the environment)"
        if os.environ.get(ENV_API_KEY):
            return f"{ENV_API_KEY} (the environment)"
        if os.environ.get(ENV_AUTH_TOKEN):
            return f"{ENV_AUTH_TOKEN} (the environment)"
        if self.key_for(name):
            return f"{credentials_path()} ({name})"
        if spec is not None and spec.local:
            return f"{name} (local; no key needed)"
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
        from .model.providers import get

        name = self.active_provider()
        try:
            env_key = get(name).env_key
        except ValueError:
            env_key = ""
        return (
            os.environ.get("CLICKTHROUGH_API_KEY")
            or (os.environ.get(env_key) if env_key else "")
            or os.environ.get(ENV_API_KEY)
            or os.environ.get(ENV_AUTH_TOKEN)
            or self.key_for(name)
        )

    @property
    def effective_base_url(self) -> str:
        from .model.providers import get

        name = self.active_provider()
        try:
            env_base = get(name).env_base
        except ValueError:
            env_base = ""
        return (
            os.environ.get("CLICKTHROUGH_BASE_URL")
            or (os.environ.get(env_base) if env_base else "")
            or os.environ.get(ENV_BASE_URL)
            or self.base_url
        )

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "StoredCredentials":
        raw_keys = data.get("keys") or {}
        return cls(
            api_key=str(data.get("api_key") or ""),
            base_url=str(data.get("base_url") or ""),
            model=str(data.get("model") or ""),
            effort=str(data.get("effort") or ""),
            provider=str(data.get("provider") or ""),
            keys=(
                {str(k): str(v) for k, v in raw_keys.items()}
                if isinstance(raw_keys, dict)
                else {}
            ),
        )


# --------------------------------------------------------------------------
# At-rest protection
# --------------------------------------------------------------------------

PROTECTION_WINDOWS = "dpapi"
PROTECTION_KEYCHAIN = "keychain"
PROTECTION_LIBSECRET = "libsecret"
PROTECTION_NONE = "none"

# Where the one key is filed in a keychain. Constant because this is one
# person's tool holding one person's key; the account is also written into the
# file, which is how a later load knows which entry it refers to.
KEY_SERVICE = "clickthrough"
KEY_ACCOUNT = "anthropic-api-key"
KEY_LABEL = "ClickThrough"


@dataclass(frozen=True)
class _Keychain:
    """A platform keychain, and the command that reaches it.

    ``command`` is an argv prefix, never a line of shell. A test points it at a
    stub executable, which is how the macOS and Linux paths are exercised on a
    machine that has neither `security` nor `secret-tool`.
    """

    kind: str
    command: tuple[str, ...]


# Two seams, both read when they are used rather than frozen at import, so a
# test can run the platform it is not on. `_PLATFORM` stands in for
# sys.platform; `_command_for` stands in for the tool lookup, so pointing the
# module at a stub executable is the only thing left that a test cannot supply.
_PLATFORM: str | None = None


def _platform() -> str:
    return _PLATFORM if _PLATFORM is not None else sys.platform


def _is_windows() -> bool:
    return _platform().startswith("win")


def _command_for(name: str) -> tuple[str, ...] | None:
    """The argv prefix for a platform tool, or None where it is not installed."""
    found = shutil.which(name)
    return (found,) if found else None


def _detect() -> _Keychain | None:
    """This platform's keychain, or None where it has none to offer."""
    platform = _platform()
    if platform == "darwin":
        # `security` ships with macOS, so an absent one is unusual; the bare
        # name is kept so a machine without it falls into the plain-text path
        # rather than reporting a protection it cannot deliver.
        return _Keychain(PROTECTION_KEYCHAIN, _command_for("security") or ("security",))
    if platform.startswith("linux"):
        command = _command_for("secret-tool")
        return _Keychain(PROTECTION_LIBSECRET, command) if command else None
    return None


def protection() -> str:
    """Which at-rest protection this platform can actually provide."""
    keychain = _detect()
    if keychain is not None:
        return keychain.kind
    if _is_windows():
        return PROTECTION_WINDOWS
    return PROTECTION_NONE


def describe_protection() -> str:
    """One sentence for a settings page, true on the platform it runs on."""
    kind = protection()
    if kind == PROTECTION_WINDOWS:
        return (
            "The key is encrypted at rest with Windows DPAPI, tied to your "
            "account, in a file only you can read."
        )
    if kind == PROTECTION_KEYCHAIN:
        return (
            "The key is stored in your login keychain through the `security` "
            "command, tied to your account, in a file only you can read."
        )
    if kind == PROTECTION_LIBSECRET:
        return (
            "The key is stored in your keyring through `secret-tool` "
            "(libsecret), tied to your login, in a file only you can read."
        )
    return (
        f"The key is written as plain text ({_platform()}): this install has no "
        "keychain to reach — macOS needs `security`, Linux needs `secret-tool` "
        "from libsecret — so at-rest encryption is not implemented here rather "
        "than assumed."
    )


def _run(keychain: _Keychain, args: list[str], *, stdin: str | None = None):
    """Run the keychain tool. A list argv, never a shell.

    An API key is user input and may hold spaces, quotes or a newline; a list
    argv passes every one of them through untouched, where a shell string would
    need quoting that is the same bug each time it is got wrong.
    """
    return subprocess.run(
        [*keychain.command, *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def _store(keychain: _Keychain, account: str, secret: str) -> None:
    """Put the key in the keychain, raising if it does not land."""
    if keychain.kind == PROTECTION_KEYCHAIN:
        result = _run(
            keychain,
            ["add-generic-password", "-a", account, "-s", KEY_SERVICE, "-w", secret, "-U"],
        )
    else:
        result = _run(
            keychain,
            ["store", "--label", KEY_LABEL, "service", KEY_SERVICE, "account", account],
            stdin=secret + "\n",
        )
    if result.returncode != 0:
        raise OSError(
            result.returncode, (result.stderr or "keychain store failed").strip()
        )


def _fetch(keychain: _Keychain, account: str) -> str:
    """The stored key, or "" when the entry is absent. Absence is not an error."""
    if keychain.kind == PROTECTION_KEYCHAIN:
        result = _run(
            keychain, ["find-generic-password", "-a", account, "-s", KEY_SERVICE, "-w"]
        )
    else:
        result = _run(keychain, ["lookup", "service", KEY_SERVICE, "account", account])
    if result.returncode != 0:
        return ""
    value = result.stdout
    # Both tools print the secret and then a newline of their own; that newline
    # is not part of it, and removing more would corrupt a value that ended in
    # one.
    return value[:-1] if value.endswith("\n") else value


def _forget(keychain: _Keychain, account: str) -> None:
    """Remove the entry, if there is one. A missing entry is not a failure."""
    try:
        if keychain.kind == PROTECTION_KEYCHAIN:
            _run(keychain, ["delete-generic-password", "-a", account, "-s", KEY_SERVICE])
        else:
            _run(keychain, ["clear", "service", KEY_SERVICE, "account", account])
    except OSError:
        pass


def _dpapi(data: bytes, *, unprotect: bool) -> bytes:
    """Call CryptProtectData / CryptUnprotectData.

    `argtypes` and `restype` are set explicitly, and not for tidiness: without
    them ctypes truncates the pointers on 64-bit Windows and the call corrupts
    memory instead of failing.
    """
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = Blob()

    if unprotect:
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(Blob), ctypes.POINTER(ctypes.c_wchar_p),
            ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(Blob),
        ]
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)
        )
    else:
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(Blob), ctypes.c_wchar_p, ctypes.POINTER(Blob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(Blob),
        ]
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)
        )

    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI call failed")
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(result.pbData)


def _protect(text: str, account: str = KEY_ACCOUNT) -> tuple[str, str]:
    """The secret as it should be written, and the protection used."""
    keychain = _detect()
    if keychain is not None:
        try:
            _store(keychain, account, text)
            # The file records the account, not the key: the value stays in the
            # keychain and never reaches the disk.
            return account, keychain.kind
        except (OSError, subprocess.SubprocessError):
            # A keychain that cannot be written must not stop the key being
            # saved — losing it silently would be worse — but the file then
            # says plain text rather than the protection that was missed. The
            # same rule as the DPAPI failure below.
            return text, PROTECTION_NONE
    if _is_windows():
        try:
            import base64

            return base64.b64encode(_dpapi(text.encode("utf-8"), unprotect=False)).decode(
                "ascii"
            ), PROTECTION_WINDOWS
        except OSError:
            pass
    return text, PROTECTION_NONE


def _unprotect(value: str, kind: str, account: str = KEY_ACCOUNT) -> str:
    if kind == PROTECTION_WINDOWS:
        try:
            import base64

            return _dpapi(base64.b64decode(value), unprotect=True).decode("utf-8")
        except (OSError, ValueError, AttributeError):
            # A file written on another machine, or under another account,
            # cannot be decrypted here. Reading it as empty is the honest
            # result: the key is not usable, and the settings page will say so
            # rather than pretending. AttributeError is the non-Windows case,
            # where the DPAPI symbols do not exist at all.
            return ""
    if kind in (PROTECTION_KEYCHAIN, PROTECTION_LIBSECRET):
        keychain = _detect()
        if keychain is None or keychain.kind != kind:
            # The entry lives in a store this machine cannot reach, so the key
            # is not usable here either.
            return ""
        try:
            return _fetch(keychain, value or account)
        except (OSError, subprocess.SubprocessError):
            return ""
    return value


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
    if not isinstance(data, dict):
        return StoredCredentials()

    kind = str(data.get("protection") or PROTECTION_NONE)
    if data.get("api_key_protected"):
        # A file this module wrote with protection: a ciphertext under DPAPI, or
        # the account a keychain entry is filed under. A file from an earlier
        # version has a plain `api_key` and no marker, and is read as it always
        # was — an upgrade must not silently forget somebody's key.
        legacy_key = _unprotect(str(data["api_key_protected"]), kind)
    else:
        legacy_key = str(data.get("api_key") or "")

    provider = str(data.get("provider") or "")
    keys: dict[str, str] = {}
    raw_keys = data.get("keys")
    if isinstance(raw_keys, dict):
        for name, entry in raw_keys.items():
            if not isinstance(entry, dict):
                continue
            entry_kind = str(entry.get("protection") or PROTECTION_NONE)
            if entry.get("value_protected"):
                keys[str(name)] = _unprotect(
                    str(entry["value_protected"]),
                    entry_kind,
                    account=f"provider:{name}",
                )
            elif entry.get("value"):
                keys[str(name)] = str(entry["value"])
    active = keys.get(provider or "anthropic") or legacy_key
    if provider and active and provider not in keys:
        keys[provider] = active
    return StoredCredentials(
        api_key=active,
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        effort=str(data.get("effort") or ""),
        provider=provider,
        keys=keys,
    )


def save(creds: StoredCredentials) -> Path:
    """Write the credentials, owner-only and protected where the OS can.

    The whole file is rewritten on every save, not merged: a key that was
    cleared must actually leave the disk, and a merge would leave the previous
    one sitting in a field nobody looked at.
    """
    directory = home()
    directory.mkdir(parents=True, exist_ok=True)
    _restrict(directory, 0o700)
    path = credentials_path()

    payload: dict[str, object] = {}
    keys = dict(creds.keys)
    if creds.api_key:
        keys[creds.provider or "anthropic"] = creds.api_key

    protected: dict[str, dict[str, str]] = {}
    for name, secret in keys.items():
        value, kind = _protect(secret, account=f"provider:{name}")
        protected[name] = {"value_protected": value, "protection": kind}

    active = creds.provider or "anthropic"
    if active in protected:
        entry = protected[active]
        # Kept for every file this version writes, so a reader from before
        # providers existed still finds the active key where it expects it.
        if entry["protection"] == PROTECTION_NONE:
            payload["api_key"] = entry["value_protected"]
        else:
            payload["api_key_protected"] = entry["value_protected"]
        payload["protection"] = entry["protection"]
    if protected:
        payload["keys"] = protected
    payload["provider"] = active
    payload["base_url"] = creds.base_url
    payload["model"] = creds.model
    payload["effort"] = creds.effort

    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _restrict(path, 0o600)
    return path


def clear() -> None:
    """Remove the stored credentials. The environment is untouched."""
    keychain = _detect()
    if keychain is not None:
        # Keys may live in the keychain rather than the file, so unlinking the
        # file is not enough to make them actually gone. One entry per provider
        # plus the legacy account the first version used.
        stored = load()
        _forget(keychain, KEY_ACCOUNT)
        for name in {*stored.keys, "anthropic", "anthropic-compatible"}:
            _forget(keychain, f"provider:{name}")
    path = credentials_path()
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# --------------------------------------------------------------------------
# Credentials for the application under test
# --------------------------------------------------------------------------

# A second file, not a second field in the first. The model key is this tool's
# own credential; these are somebody else's application's, used only by a
# grey-box adversarial run. Keeping them apart means clearing one cannot clear
# the other, and a settings page can list target references without ever
# touching the model key.
APP_KEY_PREFIX = "app-credential"


@dataclass
class AppCredential:
    """A username and password for the application under test.

    ``password`` is deliberately absent from every display method. ``redacted``
    is what a settings page or a CLI listing may print; it names the reference
    and whether a secret exists, never the secret itself.
    """

    ref: str
    username: str = ""
    password: str = ""
    extra: dict[str, str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.extra is None:
            self.extra = {}

    def redacted(self) -> dict[str, object]:
        return {
            "ref": self.ref,
            "username": self.username,
            "has_password": bool(self.password),
            "extra": sorted(self.extra),
        }


def app_credentials_path() -> Path:
    return home() / APP_FILE_NAME


def _load_app_file() -> dict[str, dict[str, object]]:
    path = app_credentials_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    refs = data.get("refs") if isinstance(data, dict) else None
    return refs if isinstance(refs, dict) else {}


def _write_app_file(refs: dict[str, dict[str, object]]) -> Path:
    directory = home()
    directory.mkdir(parents=True, exist_ok=True)
    _restrict(directory, 0o700)
    path = app_credentials_path()
    path.write_text(json.dumps({"refs": refs}, indent=2) + "\n", encoding="utf-8")
    _restrict(path, 0o600)
    return path


def save_app_credentials(cred: AppCredential) -> Path:
    """Store one target's credentials, protecting the password at rest.

    The reference is the name a scenario uses (``credentials_ref``), not a URL:
    a run should not have to spell a target's address in the same field that
    names which secret to use.
    """
    refs = _load_app_file()
    entry: dict[str, object] = {
        "username": cred.username,
        "extra": dict(cred.extra),
    }
    if cred.password:
        value, kind = _protect(cred.password, account=f"{APP_KEY_PREFIX}:{cred.ref}")
        if kind == PROTECTION_NONE:
            entry["password"] = value
        else:
            entry["password_protected"] = value
        entry["protection"] = kind
    else:
        entry["protection"] = PROTECTION_NONE
    refs[cred.ref] = entry
    return _write_app_file(refs)


def load_app_credentials(ref: str) -> AppCredential | None:
    """One target's credentials, or None when the reference is not stored."""
    if not ref:
        return None
    entry = _load_app_file().get(ref)
    if not isinstance(entry, dict):
        return None
    kind = str(entry.get("protection") or PROTECTION_NONE)
    if entry.get("password_protected"):
        password = _unprotect(
            str(entry["password_protected"]), kind, account=f"{APP_KEY_PREFIX}:{ref}"
        )
    else:
        password = str(entry.get("password") or "")
    extra = entry.get("extra") or {}
    return AppCredential(
        ref=ref,
        username=str(entry.get("username") or ""),
        password=password,
        extra={str(k): str(v) for k, v in extra.items()} if isinstance(extra, dict) else {},
    )


def credential_placeholders(cred: AppCredential | None) -> dict[str, str]:
    """The names a prompt may use in place of the values.

    The model is given the names, never the secrets. The runner substitutes a
    value only at the keyboard, so the provider and the trace see the name.
    """
    if cred is None:
        return {}
    out: dict[str, str] = {}
    if cred.username:
        out["username"] = cred.username
    if cred.password:
        out["password"] = cred.password
    for key, value in (cred.extra or {}).items():
        if not value:
            continue
        name = re.sub(r"[^A-Za-z0-9_]+", "_", str(key)).strip("_") or "value"
        out[name] = str(value)
    return out


def reveal_credentials(text: str, cred: AppCredential | None) -> str:
    """Replace ``{{name}}`` placeholders with the real values for typing."""
    for name, value in credential_placeholders(cred).items():
        text = text.replace("{{" + name + "}}", value)
    return text


def redact_credentials(text: str, cred: AppCredential | None) -> str:
    """Replace known secret values with their placeholders before persistence.

    Values shorter than three characters are left alone: replacing a two-letter
    username everywhere would turn a trace into noise without meaningfully
    hiding the secret. Passwords are normally longer than the floor.
    """
    for name, value in credential_placeholders(cred).items():
        if len(value) >= 3:
            text = text.replace(value, "{{" + name + "}}")
    return text


def list_app_credentials() -> list[dict[str, object]]:
    """Every stored reference, redacted. Never returns a password."""
    out = []
    for ref in sorted(_load_app_file()):
        cred = load_app_credentials(ref)
        if cred is not None:
            out.append(cred.redacted())
    return out


def clear_app_credentials(ref: str) -> bool:
    """Forget one reference, including a keychain entry. True if it existed."""
    refs = _load_app_file()
    if ref not in refs:
        return False
    keychain = _detect()
    if keychain is not None:
        _forget(keychain, f"{APP_KEY_PREFIX}:{ref}")
    del refs[ref]
    _write_app_file(refs)
    return True


def _restrict(path: Path, mode: int) -> None:
    """Best-effort owner-only.

    POSIX honours this. Windows has no equivalent without ACL plumbing, so the
    file keeps whatever the user profile gives it, and this module does not
    claim to tighten it.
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
