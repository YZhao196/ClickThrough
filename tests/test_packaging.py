"""The engine as a package, and the claim that it needs nothing installed.

Two things are checked here that nothing else can check, because both are
statements about the package rather than about a function in it:

- **The core resolves no third-party dependency.** Every import of `anthropic`
  and `playwright` in this package is inside a function, which is what lets the
  installer carry its own interpreter and what makes the README's "stdlib only"
  a property rather than a coincidence. A single module-level import would move
  both extras from optional to required, and nothing would fail until somebody
  ran the tool without them.
- **The declared pins agree with the ones the installer builds against.** The
  versions live in two places — `pyproject.toml`, which the engine reads, and
  `desktop/scripts/bundle-python.mjs`, which stages the interpreter the packaged
  app runs. Two lists that must match and are never compared is how a package
  ships with a different playwright than the one that was tested.
"""

from __future__ import annotations

import ast
import pathlib
import re
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "clickthrough"
BUNDLER = ROOT / "desktop" / "scripts" / "bundle-python.mjs"

OPTIONAL = {"anthropic": "model", "playwright": "browser"}


def manifest() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)


def _module_level_imports(path: pathlib.Path) -> set[str]:
    """Third-party names imported at module scope, by reading the AST.

    Read rather than imported: `import clickthrough.cli` would execute the
    module, and the whole point is to describe what happens when it executes.
    Imports nested inside a function, a class body or a `try` at module scope
    still count as module-level when the guard is only a `try` — a module that
    raises `ImportError` on load is not optional in the sense claimed here — so
    this reports a name if it appears anywhere outside a function or class.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()

    def walk(node: ast.AST, *, deferred: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                walk(child, deferred=True)
            elif isinstance(child, ast.Import):
                if not deferred:
                    for alias in child.names:
                        found.add(alias.name.split(".")[0])
                walk(child, deferred=deferred)
            elif isinstance(child, ast.ImportFrom):
                if not deferred and child.module:
                    found.add(child.module.split(".")[0])
                walk(child, deferred=deferred)
            else:
                walk(child, deferred=deferred)

    walk(tree, deferred=False)
    return found


class TheCoreNeedsNothingInstalled(unittest.TestCase):
    def _offenders(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for path in sorted(PACKAGE.rglob("*.py")):
            for name in _module_level_imports(path) & OPTIONAL.keys():
                found.setdefault(name, []).append(path.relative_to(ROOT).as_posix())
        return found

    def test_no_optional_dependency_is_imported_at_module_scope(self):
        offenders = self._offenders()
        self.assertEqual(
            offenders,
            {},
            "an optional dependency became required: "
            + ", ".join(f"{k} in {v}" for k, v in offenders.items()),
        )

    def test_every_optional_dependency_is_declared_as_an_extra(self):
        extras = manifest()["project"]["optional-dependencies"]
        for name, extra in OPTIONAL.items():
            self.assertIn(extra, extras, f"{name} has no `{extra}` extra")
            self.assertTrue(
                any(spec.startswith(name) for spec in extras[extra]),
                f"the `{extra}` extra does not name {name}",
            )

    def test_the_core_is_dependency_free(self):
        self.assertEqual(manifest()["project"]["dependencies"], [])


class ThePinsAgreeWithTheInstaller(unittest.TestCase):
    def _bundled(self) -> dict[str, str]:
        text = BUNDLER.read_text(encoding="utf-8")
        block = re.search(r"const PACKAGES = \[(.*?)\];", text, flags=re.S)
        self.assertIsNotNone(block, "the bundler no longer declares PACKAGES")
        pins: dict[str, str] = {}
        for spec in re.findall(r"'([^']+)'", block.group(1)):
            name, _, version = spec.partition("==")
            pins[name] = version
        return pins

    def test_the_versions_are_the_same_in_both_places(self):
        bundled = self._bundled()
        extras = manifest()["project"]["optional-dependencies"]
        declared = {
            spec.partition("==")[0]: spec.partition("==")[2]
            for specs in extras.values()
            for spec in specs
        }
        self.assertEqual(
            declared,
            bundled,
            "the packaged interpreter would run a different version than the "
            "extras declare",
        )

    def test_every_pin_is_exact(self):
        """A range here and an exact pin there is how the two disagree silently."""
        extras = manifest()["project"]["optional-dependencies"]
        for extra, specs in extras.items():
            for spec in specs:
                self.assertIn("==", spec, f"the `{extra}` extra does not pin {spec}")


class ThePackageDescribesItself(unittest.TestCase):
    def test_the_console_script_points_at_a_real_callable(self):
        script = manifest()["project"]["scripts"]["clickthrough"]
        module_name, _, attribute = script.partition(":")
        self.assertTrue(module_name and attribute, f"unusable script target {script!r}")
        module = __import__(module_name, fromlist=[attribute])
        self.assertTrue(callable(getattr(module, attribute, None)))

    def test_the_declared_version_is_read_from_the_package(self):
        spec = manifest()["tool"]["setuptools"]["dynamic"]["version"]["attr"]
        module_name, _, attribute = spec.partition(".")
        module = __import__(module_name, fromlist=[attribute])
        self.assertEqual(getattr(module, attribute), __import__("clickthrough").__version__)

    def test_the_readme_the_manifest_names_exists(self):
        self.assertTrue((ROOT / manifest()["project"]["readme"]).exists())


if __name__ == "__main__":
    unittest.main()
