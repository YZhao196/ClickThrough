"""Runs grouped by what they were pointed at.

A project is **derived, not stored**. Every run already records its target, so
there is nothing to create, name, or keep in step with anything — the grouping
is a pure function of the runs that exist, and a project appears the first time
somebody points a run at that application and disappears when the last of its
runs does.

**The target is not the folder.** A folder is the correctness key a source
review reads, and a run against a site somebody already has serving does not
need one. Keying on the folder alone filed exactly that run — against a live
site — under whichever directory happened to be passed as its correctness key,
which put it in a project that had nothing to do with it. So the key is the
folder when there is one and the address when there is not.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from ..runapp import slug

# A run with neither: the regression harness, which is dispatched at a
# constructed application rather than one on disk. It gets one project rather
# than being dropped, because a run nobody can see is worse than a run filed
# under a plain heading.
NO_TARGET = "no target"

# Neither a folder nor an address produced the key.
_KEY_NONE = "none"


def origin(url: str) -> str:
    """``scheme://host[:port]``, lowercased — the site, not the page.

    A project is the application, so two runs on different pages of one site
    belong together and a run on a staging host does not belong with production.
    """
    parts = urlsplit((url or "").strip())
    if not parts.hostname:
        return ""
    netloc = parts.hostname.lower()
    # `www.` and bare are the same site in every case that matters, and two
    # projects for one application is precisely what this is meant to stop.
    if netloc.startswith("www."):
        netloc = netloc[4:]
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    return f"{parts.scheme or 'http'}://{netloc}"


def target_key(*, folder: str | None, url: str = "") -> str:
    """What two runs must share to belong to the same project.

    The folder is normalised through ``normcase`` before hashing: on a
    case-insensitive filesystem ``C:\\Work\\App`` and ``c:/work/app`` are one
    directory, and grouping them separately would split a project in two the
    first time somebody typed it differently.
    """
    if folder:
        try:
            resolved = str(Path(folder).expanduser().resolve())
        except OSError:  # a folder that has since been moved or unmounted
            resolved = str(folder)
        return f"folder:{os.path.normcase(resolved)}"
    site = origin(url)
    return f"url:{site}" if site else _KEY_NONE


def project_id(key: str, name: str) -> str:
    """A legal URL segment for this target, stable across runs.

    It cannot be the folder or the address itself: both contain the characters
    the artifact guard refuses in a path segment — ``/``, ``\\``, ``.``, a drive
    letter. A slug of the name plus a short digest of the key is readable,
    survives that guard unchanged, and keeps two folders with the same basename
    apart without a numeric suffix that would renumber itself.

    A digest of the *key*, not the name, so renaming a folder moves its project
    id only if the path moved — and the id is recomputed from the runs every
    time, so nothing has to be migrated when it does.
    """
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    return f"{slug(name) if name else 'project'}-{digest}"


def name_for(row: dict[str, Any]) -> str:
    """What to call a target in a list, in the fewest words that identify it."""
    folder = str(row.get("folder") or "")
    if folder:
        return Path(folder).name or folder
    site = origin(str(row.get("target_url") or ""))
    if site:
        return site.split("://", 1)[-1]
    return NO_TARGET


# Tokens that are initialisms in every directory name they appear in. Kept
# short on purpose: guessing "Ai" should be "AI" and "Cad" should not be "CAD"
# is a coin flip, and a wrong guess is more conspicuous than a plain word.
_INITIALISMS = frozenset(
    {
        "api", "cli", "cms", "crm", "css", "csv", "db", "html", "http", "https",
        "json", "pdf", "sdk", "sql", "svg", "ui", "url", "ux", "xml",
    }
)


def _words(raw: str) -> list[str]:
    """Split an identifier into words, on separators and on case boundaries.

    A folder is named by whoever made it and the conventions do not agree:
    ``build-nexus``, ``build_nexus`` and ``buildNexus`` are one name written
    three ways. Splitting on all three is what makes one title out of them.
    """
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", raw)
    return [w for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]


# A folder named after the day it was made — `2026-09-25-agentic-ux-tester` —
# is common enough here to be worth recognising, because title-casing it turns
# the date into three unrelated numbers: "2026 09 25 Agentic UX Tester".
_LEADING_DATE = re.compile(r"^(\d{4})[-_](\d{2})[-_](\d{2})[-_ ]+(.+)$")


def title_for(name: str) -> str:
    """A target's name as a title rather than as an identifier.

    The project list is read by a person, and every name in it arrives as
    whatever the machine called it — a folder basename, or a host. Rendering
    that raw put ``buildnexus-design-system`` at the top of a page as if it were
    a heading. It is a heading, so it reads like one: "Buildnexus Design System".

    Case is not recovered, because it cannot be. A folder named
    ``buildnexus`` has thrown away the capital N, and inventing it by matching
    the name against anything else would be guessing at a brand rather than
    reading a field.
    """
    if not name or name == NO_TARGET:
        return "No target"

    dated = _LEADING_DATE.match(name)
    if dated:
        rest = title_for(dated.group(4))
        return f"{dated.group(1)}-{dated.group(2)}-{dated.group(3)} {rest}"

    # A host is one name, not words separated by dots: splitting `bbc.co.uk`
    # would produce "Bbc Co Uk". Its first letter is capitalised and the rest is
    # left exactly as the site writes it. `www.` carries no meaning and is
    # dropped, the same way `origin` drops it when deciding what a project is.
    if "://" not in name and "." in name and " " not in name:
        host = name[4:] if name.lower().startswith("www.") else name
        return host[:1].upper() + host[1:]

    out = []
    for word in _words(name):
        low = word.lower()
        if low in _INITIALISMS:
            out.append(low.upper())
        elif word.isupper() and len(word) > 1:
            out.append(word)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out) if out else name


@dataclass
class Project:
    """One application, and every run pointed at it."""

    id: str
    key: str
    # The target as a title for the heading, and as its own path or address in
    # `where` — the page shows both, because a title alone loses the string
    # somebody would type to find it again.
    name: str
    folder: str
    url: str
    start: str
    runs: list[dict[str, Any]] = field(default_factory=list)
    # Filled in by the page-data layer, which is where the store is: a folder
    # of pure grouping functions has no business reading traces.
    preview_ref: str = ""
    live_run_id: str = ""

    @property
    def run_count(self) -> int:
        return len(self.runs)

    @property
    def in_progress(self) -> int:
        return sum(1 for r in self.runs if r.get("state") in ("starting", "running"))

    @property
    def last_when(self) -> str:
        """When this project was last touched.

        Read from `sort_when`, which is the field the run list itself orders by
        and the one a starting job is guaranteed to carry. Reading `when`
        instead happened to work on real rows, because they carry both — which
        is exactly the kind of coincidence that stops being true later.
        """
        if not self.runs:
            return ""
        newest = self.runs[0]
        return str(newest.get("sort_when") or newest.get("when") or "")

    @property
    def newest(self) -> dict[str, Any] | None:
        return self.runs[0] if self.runs else None

    @property
    def where(self) -> str:
        """The path, or the address, or both — whatever identifies the target."""
        parts = [p for p in (self.folder, self.url) if p]
        return " · ".join(parts)


def projects_index(rows: Iterable[dict[str, Any]]) -> list[Project]:
    """Group run rows into projects, most recently active first.

    The project takes its name and its displayed path from its **newest** run:
    a target that was pointed at a folder and later at an address is one
    project, and describing it by the most recent way it was reached is the
    least surprising answer.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = target_key(
            folder=row.get("folder"), url=str(row.get("target_url") or "")
        )
        grouped.setdefault(key, []).append(row)

    projects: list[Project] = []
    for key, group in grouped.items():
        group.sort(key=lambda r: str(r.get("sort_when") or ""), reverse=True)
        newest = group[0]
        # The id comes from the identifier, not the title, so a project's URL is
        # the same whatever the title becomes — and `slug` lowercases and
        # hyphenates anyway, so the two agree today and are not required to.
        identifier = name_for(newest)
        name = title_for(identifier)
        projects.append(
            Project(
                id=project_id(key, identifier),
                key=key,
                name=name,
                folder=str(newest.get("folder") or ""),
                url=str(newest.get("target_url") or ""),
                start=str(newest.get("target_start") or ""),
                runs=group,
            )
        )
    projects.sort(key=lambda p: p.last_when, reverse=True)
    return projects


def find(projects: Iterable[Project], wanted: str) -> Project | None:
    for project in projects:
        if project.id == wanted:
            return project
    return None
