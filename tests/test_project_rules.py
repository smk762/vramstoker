"""CLAUDE.md "Never hand-edit a version".

The version comes from the git tag (hatch-vcs), so nothing in the tree may carry one: pyproject declares it
``dynamic``, never sets it, and the generated ``_version.py`` is gitignored and untracked.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = "src/vramstoker/_version.py"


def _project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, check=False, capture_output=True, text=True)


def test_version_is_dynamic_and_never_set_by_hand() -> None:
    project = _project()["project"]
    assert "version" in project.get("dynamic", []), "[project].dynamic must list 'version' (hatch-vcs)"
    assert "version" not in project, f"a hand-set version = {project.get('version')!r}; tag vX.Y.Z to release"


def test_version_comes_from_hatch_vcs() -> None:
    data = _project()
    assert "hatch-vcs" in " ".join(data["build-system"]["requires"])
    assert data["tool"]["hatch"]["version"]["source"] == "vcs"


def test_the_generated_version_file_is_gitignored_and_untracked() -> None:
    # --no-index: a tracked path is not reported as ignored, which would hide the untracked check.
    ignored = _git("check-ignore", "--no-index", "-q", VERSION_FILE)
    assert ignored.returncode == 0, f"{VERSION_FILE} must be gitignored"
    tracked = _git("ls-files", "--error-unmatch", VERSION_FILE)
    assert tracked.returncode != 0, f"{VERSION_FILE} is tracked: it is generated"


COLOUR = re.compile(r"#[0-9a-f]{3,8}\b|\b(?:rgb|hsl|hwb|lab|lch|oklab|oklch)a?\(", re.I)
OWN_TOKEN = re.compile(r"--(?:vs-[a-z-]+|dh-accent|dh-on-accent)\s*:")


def _colour_literals(css: str) -> list[str]:
    """Declarations that write a colour instead of naming a token. Defining one of our own tokens is where one goes."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [
        d
        for d in (d.strip() for d in re.findall(r"[^{};]+(?=[;}])", css))
        if COLOUR.search(d) and not OWN_TOKEN.match(d)
    ]


def test_dashboard_colours_come_from_tokens() -> None:
    """CLAUDE.md: ``--dh-*``, or a ``--vs-*`` defined in app.css. A literal does not follow the theme."""
    sheets = sorted((ROOT / "src/vramstoker/ui").glob("*.css"))  # not vendor/, which defines the tokens
    assert sheets
    assert {s.name: found for s in sheets if (found := _colour_literals(s.read_text(encoding="utf-8")))} == {}


def test_the_colour_check_sees_a_literal_and_allows_a_token() -> None:
    assert _colour_literals("a { color: #fff; background: rgb(0 0 0 / .4) }") == [
        "color: #fff",
        "background: rgb(0 0 0 / .4)",
    ]
    assert (
        _colour_literals(":root { --vs-x: #fff; /* #000 */ } a { color: var(--vs-x) } #abc-panel { margin: 0 }") == []
    )


def test_the_colour_check_strips_before_matching_tokens() -> None:
    assert _colour_literals(":root {\n  --vs-brand: #ff8800;\n}") == []
