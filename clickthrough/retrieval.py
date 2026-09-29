"""Repository retrieval: the reviewer's first input. Design §4.2, §15 q4.

§4.2 fixes three inputs, and the first is *"retrieved source relevant to the
traversed routes — not the whole repository"*. Until now that input was served
by the declarative app model, which is fine for a harness and wrong for a
customer: §4.1 says source and routing are the only defensible ground for
calling a click unnecessary, and the model is not source.

What this module does, and what it deliberately does not:

- It maps the screens a run actually faced to the files that implement them,
  using a per-tenant map, and returns bounded excerpts rather than the tree.
- A citation from the reviewer is a real ``path:line`` and is resolved against
  the checkout before the finding is accepted, which is what stops a
  hallucinated route corrupting the unnecessary-click metric (§4.5).
- **§15 q4 is answered only where it is mechanical.** The access model is three
  configured things, all enforced on *read* through ``_safe_path``: include and
  exclude globs scope which files a tenant may be read from, a subpath says
  where the tenant's app sits inside a monorepo so its paths stay inside that
  app rather than merely inside the checkout, and a shallow, sparse, or
  incomplete checkout is *reported* — a mapped file that is missing, excluded,
  or out of the app root is named in the payload, because a silently absent
  file is indistinguishable from a screen that has no source, which is exactly
  the corruption §4.5 warns about.
- **SSO is not answered, and is not faked.** There is no authentication service
  here, and a retriever that invented one would be scaffolding, not a decision.
  This module reads no credentials and trusts its process's filesystem access;
  a real deployment puts the checkout on the far side of whatever authenticates
  the tenant, and the scope globs are the second line, not the first.

**Nothing here ever reaches a test agent.** The reviewer is the only component
with repository knowledge and it runs strictly downstream of the trace (§2.3,
§4.4). Retrieval is called from the pipeline, never from the runner.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from .apps.base import App, Screen

# The default way a control is located in source. Matches the refs the fixture
# repository carries; a real tenant would configure its own pattern.
DEFAULT_MARKER = 'data-ref="{ref}"'

# Bounds. §4.2 asks for the relevant source, not the repository, so both the
# number of files and the bytes returned are capped rather than trusted.
MAX_FILES_PER_SCREEN = 4
MAX_TOTAL_BYTES = 48_000
EXCERPT_CONTEXT = 2

# Retrieval that cannot complete must say so, but a real repository can produce
# a great many unreadable or excluded files at once. The list is capped and the
# cap is itself reported, so "nothing to report" and "too much to report" never
# look alike.
MAX_NOTES = 24


@dataclass(frozen=True)
class SourceExcerpt:
    """One control, located in source."""

    path: str  # config-relative (to the app root), always with forward slashes
    line: int  # 1-based
    text: str

    @property
    def citation(self) -> str:
        return f"{self.path}:{self.line}"


@dataclass
class RepoConfig:
    """Per-tenant retrieval configuration. One defensible reading of §15 q4."""

    repo_ref: str
    root: Path
    # (app id, screen route) -> the files that implement that screen. Routing
    # files are app-specific, so this is configuration rather than inference;
    # guessing it is how a retrieval layer starts citing the wrong file.
    route_files: dict[str, tuple[str, ...]] = field(default_factory=dict)
    marker: str = DEFAULT_MARKER
    # Monorepo layout: a repository holds several apps, and the tenant's app is
    # a subtree of it. ``route_files`` and the scope globs below are relative
    # to this subpath, so a config never repeats the checkout prefix — and a
    # path that climbs back out of the subpath is refused even when it lands
    # inside the checkout. Empty means the whole checkout is the app.
    subpath: str = ""
    # Scoped read-only access. §4.2 asks for the source relevant to the
    # traversed routes, not the repository, so a tenant names the parts of its
    # app the reviewer may read. Globs are matched against the subpath-relative
    # path; an empty ``include`` means everything under the subpath, and
    # ``exclude`` always wins over it.
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    @staticmethod
    def key(app_id: str, route: str) -> str:
        return f"{app_id}|{route}"

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, root: Path) -> "RepoConfig":
        files = {
            str(k): tuple(v) for k, v in (data.get("route_files") or {}).items()
        }
        return cls(
            repo_ref=str(data.get("repo_ref") or ""),
            root=Path(root),
            route_files=files,
            marker=str(data.get("marker") or DEFAULT_MARKER),
            subpath=_clean_subpath(data.get("subpath")),
            include=tuple(str(g) for g in (data.get("include") or ())),
            exclude=tuple(str(g) for g in (data.get("exclude") or ())),
        )

    @classmethod
    def load(cls, path: str | Path) -> "RepoConfig":
        p = Path(path)
        data = json.loads(p.read_text(encoding="utf-8"))
        root = Path(data.get("root") or p.parent)
        if not root.is_absolute():
            root = (p.parent / root).resolve()
        return cls.from_dict(data, root=root)


def _clean_subpath(value: Any) -> str:
    """Normalise a configured subpath, or "" for none."""
    text = str(value or "").strip().strip("/\\")
    return "" if text in ("", ".") else text


def _glob(pattern: str) -> str:
    """Normalise a scope pattern.

    A bare directory ("web/") means its whole subtree, because that is how a
    tenant writing a scope by hand means it, and ``fnmatch`` would otherwise
    match only a file literally called ``web/``.
    """
    text = pattern.strip().replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    return text + "*" if text.endswith("/") else text


@dataclass
class ScreenAccess:
    """What retrieval could and could not do for one screen.

    Carried alongside the files so an incomplete result is *reported*: a file
    that is missing, excluded, or rejected is named rather than dropped. An
    empty file list is otherwise read as "this screen has no source", which is
    the same shape as a screen the reviewer simply could not see (§4.5).
    """

    files: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)


class RepoSource:
    """Read-only access to one checkout, scoped to the screens a run faced."""

    def __init__(self, config: RepoConfig) -> None:
        self.config = config
        self.root = config.root.resolve()
        self._cache: dict[str, ScreenAccess] = {}
        self._bytes = 0
        self._notes: list[dict[str, str]] = []
        self._note_keys: set[tuple[str, str]] = set()
        self._notes_capped = False
        self._include = tuple(_glob(g) for g in config.include)
        self._exclude = tuple(_glob(g) for g in config.exclude)
        self.base = self._resolve_base()

    # -- configuration ----------------------------------------------------

    @classmethod
    def from_env(cls, repo_ref: str | None) -> "RepoSource | None":
        """Build from the environment, or return None if no repo is configured.

        ``CLICKTHROUGH_REPO_CONFIG`` points at a JSON file. Absent, retrieval is
        simply not configured and the pipeline falls back to the declarative
        model — a checkout with no configuration behaves exactly as before.

        A configured checkout serves a scenario that names its repository, and
        also one that names none: retrieval is per tenant, and a tenant has one
        repository. It does **not** serve a scenario that names a different one,
        because retrieving the wrong source and citing it with confidence is
        worse than retrieving nothing.
        """
        path = os.environ.get("CLICKTHROUGH_REPO_CONFIG")
        if not path:
            return None
        config = RepoConfig.load(path)
        if repo_ref and config.repo_ref and config.repo_ref != repo_ref:
            return None
        if not config.root.is_dir():
            return None
        return cls(config)

    @property
    def identity(self) -> str:
        base = f"{self.config.repo_ref}@{self.root}"
        return f"{base}#{self.config.subpath}" if self.config.subpath else base

    @property
    def notes(self) -> list[dict[str, str]]:
        """Conditions that made retrieval incomplete, for the caller to see.

        A file the route map names but the checkout lacks, one the scope
        excludes, or one whose path leaves the app root must be visible. A
        silently absent file looks exactly like a screen with no source, and
        §4.5 is explicit that retrieval quality is load-bearing.
        """
        return [dict(n) for n in self._notes]

    def _resolve_base(self) -> Path:
        """The tenant's app root: the checkout, or its configured subpath.

        A subpath that escapes the checkout is refused, and one that is not
        present is *reported* rather than widened to the whole checkout — this
        is a monorepo, and silently reading a sibling app is the failure the
        scope exists to prevent.
        """
        sub = self.config.subpath
        if not sub:
            return self.root
        candidate = (self.root / sub).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError:
            self._note("bad_subpath", sub, "subpath escapes the checkout; ignored")
            return self.root
        if not candidate.is_dir():
            # A shallow or sparse checkout: the app is simply not in it. Reads
            # then fail as missing files, which is reported rather than empty.
            self._note("subpath_missing", sub, "the configured subpath is not in this checkout")
        return candidate

    def _in_scope(self, rel: str) -> bool:
        posix = rel.replace("\\", "/")
        if any(fnmatch(posix, pat) for pat in self._exclude):
            return False
        if self._include and not any(fnmatch(posix, pat) for pat in self._include):
            return False
        return True

    def _note(self, kind: str, subject: str, detail: str = "") -> None:
        key = (kind, subject)
        if key in self._note_keys:
            return
        self._note_keys.add(key)
        if len(self._notes) >= MAX_NOTES:
            self._notes_capped = True
            return
        entry = {"kind": kind, "path": subject}
        if detail:
            entry["detail"] = detail
        self._notes.append(entry)

    # -- retrieval --------------------------------------------------------

    def files_for(self, app: App, screen: Screen) -> list[str]:
        return self._access(app, screen).files

    def _access(self, app: App, screen: Screen) -> ScreenAccess:
        key = self.config.key(app.id, screen.route)
        if key in self._cache:
            return self._cache[key]
        candidates = list(self.config.route_files.get(key, ()))
        if not candidates:
            # No configured map for this screen: locate the files by the refs
            # the screen declares. Slower and less precise, and stated as such
            # rather than silently returning nothing.
            candidates = self._search_for_refs(screen)
            if not candidates and (self._include or self._exclude):
                self._note(
                    "no_source_in_scope",
                    key,
                    "no in-scope file matched; the scope may exclude this screen's source",
                )
        access = ScreenAccess()
        for rel in candidates:
            if self._safe_rel(rel) is None:
                access.rejected.append(rel)
                self._note("rejected_path", rel, "resolves outside the app root")
                continue
            if not self._in_scope(rel):
                access.excluded.append(rel)
                self._note("out_of_scope", rel, "excluded by the retrieval scope")
                continue
            target = self._safe_path(rel)
            if target is None or not target.is_file():
                access.missing.append(rel)
                self._note("missing_file", rel, "named by the route map but not in the checkout")
                continue
            access.files.append(rel)
        access.files = access.files[:MAX_FILES_PER_SCREEN]
        self._cache[key] = access
        return access

    def _search_for_refs(self, screen: Screen) -> list[str]:
        wanted = {
            self.config.marker.format(ref=n.ref)
            for n in screen.nodes
            if n.role != "form"
        }
        if not wanted:
            return []
        found: list[str] = []
        for path in sorted(self.base.rglob("*")):
            if not path.is_file() or path.stat().st_size > MAX_TOTAL_BYTES:
                continue
            rel = path.relative_to(self.base).as_posix()
            if not self._in_scope(rel):
                # Never read out of scope, not even to decide whether to skip.
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                self._note("unreadable", rel, "could not be read while searching for controls")
                continue
            if any(marker in text for marker in wanted):
                found.append(rel)
        return found

    def locate(self, app: App, screen: Screen, ref: str) -> SourceExcerpt | None:
        """Find the control's declaration in source, or return None."""
        marker = self.config.marker.format(ref=ref)
        for rel in self.files_for(app, screen):
            target = self._safe_path(rel)
            if target is None:
                continue
            try:
                lines = target.read_text(encoding="utf-8").splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for number, line in enumerate(lines, start=1):
                if marker in line:
                    return SourceExcerpt(path=rel, line=number, text=line.strip())
        return None

    def citation(self, app: App, screen: Screen, ref: str) -> str | None:
        excerpt = self.locate(app, screen, ref)
        return excerpt.citation if excerpt else None

    def resolve(self, citation: str) -> bool:
        """Whether a cited ``path:line`` exists in the readable scope.

        This is the guard §4.5 asks for. A reviewer that invents
        ``web/routes/team.tsx:9999`` is caught here rather than being published
        as a code reference — and so is one citing a file the scope excludes.
        """
        path, _, line = citation.rpartition(":")
        if not path or not line.isdigit():
            return False
        target = self._safe_path(path)
        if target is None or not target.is_file():
            return False
        try:
            count = len(target.read_text(encoding="utf-8").splitlines())
        except (UnicodeDecodeError, OSError):
            return False
        return 1 <= int(line) <= count

    def payload(self, app: App, screens: set[str]) -> dict[str, Any]:
        """The retrieved source for the screens a run faced. §4.2 input 1."""
        source: dict[str, Any] = {}
        citations: dict[str, str] = {}
        files_seen: set[str] = set()
        for screen_id in sorted(screens):
            screen = app.screens.get(screen_id)
            if screen is None:
                continue
            access = self._access(app, screen)
            entries: list[dict[str, Any]] = []
            for rel in access.files:
                if rel in files_seen:
                    continue
                files_seen.add(rel)
                excerpt = self._excerpt(rel)
                if excerpt is None:
                    continue
                entries.append(excerpt)
                self._bytes += len(excerpt["text"])
                if self._bytes > MAX_TOTAL_BYTES:
                    break
            for node in screen.nodes:
                if node.role == "form":
                    continue
                found = self.citation(app, screen, node.ref)
                if found:
                    citations[f"{screen_id}:{node.ref}"] = found
            # A screen with something configured for it and nothing delivered
            # stays in the payload with the shortfall named. Dropping it would
            # make an incomplete retrieval indistinguishable from no source.
            reported = access.missing or access.excluded or access.rejected
            if entries or reported:
                entry: dict[str, Any] = {"route": screen.route, "files": entries}
                for attr, label in (
                    ("missing", "missing_files"),
                    ("excluded", "excluded_files"),
                    ("rejected", "rejected_paths"),
                ):
                    value = getattr(access, attr)
                    if value:
                        entry[label] = list(value)
                source[screen_id] = entry
        repo: dict[str, Any] = {
            "ref": self.config.repo_ref,
            "root": str(self.root),
            "files_retrieved": len(files_seen),
            "bytes_retrieved": self._bytes,
            "bounds": {
                "files_per_screen": MAX_FILES_PER_SCREEN,
                "total_bytes": MAX_TOTAL_BYTES,
            },
        }
        scope = {
            "subpath": self.config.subpath,
            "include": list(self.config.include),
            "exclude": list(self.config.exclude),
        }
        if any(scope.values()):
            # Only present when a scope was configured, so a flat checkout's
            # payload is unchanged from before this access model existed.
            repo["scope"] = scope
        if self._notes:
            repo["notes"] = self.notes
            if self._notes_capped:
                repo["notes_truncated"] = True
        return {"repo": repo, "screens": source, "citations": citations}

    # -- internals --------------------------------------------------------

    def _excerpt(self, rel: str) -> dict[str, Any] | None:
        target = self._safe_path(rel)
        if target is None:
            return None
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            self._note("unreadable", rel, "not valid UTF-8; skipped")
            return None
        except OSError as exc:
            self._note("unreadable", rel, f"could not be read: {exc}")
            return None
        if len(text) > MAX_TOTAL_BYTES:
            text = text[:MAX_TOTAL_BYTES]
        return {"path": rel, "text": text}

    def _safe_rel(self, rel: str) -> Path | None:
        """Resolve a config-relative path, contained in the app root.

        Paths are relative to the subpath, not the checkout, so containment is
        checked against the app root: a monorepo's sibling apps are inside the
        checkout and outside the tenant's scope.
        """
        if not rel or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
            return None
        candidate = (self.base / rel).resolve()
        try:
            candidate.relative_to(self.base)
        except ValueError:
            return None
        return candidate

    def _safe_path(self, rel: str) -> Path | None:
        """A config-relative path that is inside the tenant's read scope.

        Read-only scope is the one part of §15 q4 that cannot be deferred: a
        retrieval layer that can be walked out of with ``..`` is a file-read
        primitive wearing a citation's clothing. The scope is the subpath plus
        the include/exclude globs, and it is enforced here on *read* — every
        read in this class goes through this method — so a route-map entry
        naming a path outside the scope cannot be used to read it.
        """
        candidate = self._safe_rel(rel)
        if candidate is None or not self._in_scope(rel):
            return None
        return candidate
