#!/usr/bin/env python3
"""Check that the installed tools match the lock files (#824).

Usage: scripts/check_setup.py node|python

The prek hooks run mdformat and ruff from .venv, and markdownlint,
commitlint and cspell from site/node_modules (prek.toml header). After a
pull of a lock bump those installs still hold the old tools until
`mise run setup` runs again, so a local `lint` could pass with a tool that
CI no longer runs. `require-setup` and `require-py-setup` in .mise.toml run
this script, and it stops with a pointer to `mise run setup` instead.
Neither check uses the network.

- `node` compares site/node_modules with site/bun.lock. Every direct
  dependency of the site must be installed, and every package that is
  installed at a path bun.lock names must have the version bun.lock
  records. A package bun.lock names but that is not installed is skipped,
  because bun leaves out optional packages for other platforms.
- `python` runs `uv sync` with the flags of `py-install-frozen` plus
  `--check --offline`. uv then reports a .venv that differs from uv.lock.
  Before that it compares the `version_info` in .venv/pyvenv.cfg with the
  version of the `python3` on PATH, which is the first `python` entry of
  .mise.toml [tools]. A .venv built with 3.14.8 ran the tests after the pin
  moved to 3.14.10: `uv sync` without `--python` keeps any .venv that
  satisfies `requires-python`, and `--check` reports a .venv to replace
  only when packages would change with it. The check also passes
  `--python` with the absolute path, like `py-install-frozen`, so uv
  compares with the same interpreter that setup installs with.

Exit codes: 0 when the install matches, 1 with the reasons on stderr, 2
for a wrong argument.
"""

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

SETUP_HINT = "Run 'mise run setup' first."

# The binaries the site tasks run by name, so a missing link fails here
# instead of as "Script not found" from bun.
REQUIRED_BINS = ("astro", "cspell")

# The `uv sync` of `py-install-frozen` in .mise.toml, which adds
# `--python "$(command -v python3)"`. tests/test_check_setup.py checks that
# the task runs exactly that command.
UV_SYNC = ["uv", "sync", "--all-groups", "--locked"]

# How many version mismatches the message lists before it gives a count.
MAX_LISTED = 5

# A comma right before a closing bracket. bun.lock is JSON with trailing
# commas, which `json` rejects. No string in bun.lock holds `,}` or `,]`
# (package names, versions, paths and base64 hashes).
TRAILING_COMMA = re.compile(r",(\s*[}\]])")


class SetupError(Exception):
    """The install does not match its lock file."""


def as_dict(value: object) -> dict[str, object] | None:
    """`value` as a dict with string keys, or None when it is not a JSON object."""
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in cast("dict[object, object]", value).items()}


def as_list(value: object) -> list[object] | None:
    """`value` as a list, or None when it is not a JSON array."""
    if not isinstance(value, list):
        return None
    return list(cast("list[object]", value))


def read_bun_lock(lock_path: Path) -> dict[str, object]:
    """Parse site/bun.lock into a dict."""
    try:
        text = lock_path.read_text(encoding="utf-8")
    except OSError as error:
        raise SetupError(f"can't read {lock_path}: {error}") from error
    try:
        data: object = json.loads(TRAILING_COMMA.sub(r"\1", text))
    except json.JSONDecodeError as error:
        raise SetupError(f"can't parse {lock_path}: {error}") from error
    lock = as_dict(data)
    if lock is None:
        raise SetupError(f"{lock_path} is not a JSON object")
    return lock


def install_path(node_modules: Path, key: str) -> Path:
    """The directory bun installs the bun.lock package `key` in.

    A key is a chain of package names: `yargs` is node_modules/yargs, and
    `@astrojs/check/yargs` is node_modules/@astrojs/check/node_modules/yargs.
    A scoped name takes two segments.
    """
    segments = key.split("/")
    path = node_modules
    index = 0
    while index < len(segments):
        if segments[index].startswith("@") and index + 1 < len(segments):
            name = f"{segments[index]}/{segments[index + 1]}"
            index += 2
        else:
            name = segments[index]
            index += 1
        if path != node_modules:
            path = path / "node_modules"
        path = path / name
    return path


def locked_version(entry: object) -> str | None:
    """The registry version of a bun.lock `packages` entry, or None for any other source.

    An entry is a list that starts with `name@version`. A git, tarball or
    workspace source has a `:` after the `@` and no plain version to compare.
    """
    fields = as_list(entry)
    if not fields:
        return None
    first = fields[0]
    if not isinstance(first, str) or "@" not in first.lstrip("@"):
        return None
    version = first.rpartition("@")[2]
    if not version or ":" in version:
        return None
    return version


def installed_version(package_dir: Path) -> str | None:
    """The version in package_dir/package.json, or None when it is not installed."""
    try:
        data: object = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise SetupError(f"can't read {package_dir / 'package.json'}: {error}") from error
    manifest = as_dict(data)
    if manifest is None:
        return None
    version = manifest.get("version")
    return version if isinstance(version, str) else None


def direct_dependencies(lock: dict[str, object]) -> list[str]:
    """The names in the root workspace's dependencies and devDependencies."""
    workspaces = as_dict(lock.get("workspaces"))
    if workspaces is None:
        raise SetupError("site/bun.lock has no `workspaces` object")
    root = as_dict(workspaces.get(""))
    if root is None:
        raise SetupError("site/bun.lock has no root workspace")
    names: list[str] = []
    for field in ("dependencies", "devDependencies"):
        names.extend(as_dict(root.get(field)) or {})
    return names


def node_problems(site: Path) -> list[str]:
    """Each way site/node_modules differs from site/bun.lock, empty when it matches."""
    node_modules = site / "node_modules"
    if not node_modules.is_dir():
        return ["site/node_modules is missing."]
    lock = read_bun_lock(site / "bun.lock")
    problems: list[str] = []
    missing = [
        name
        for name in direct_dependencies(lock)
        if installed_version(install_path(node_modules, name)) is None
    ]
    if missing:
        problems.append(f"site/node_modules lacks {', '.join(missing)}.")
    missing_bins = [name for name in REQUIRED_BINS if not (node_modules / ".bin" / name).exists()]
    if missing_bins:
        problems.append(f"site/node_modules/.bin lacks {', '.join(missing_bins)}.")
    packages = as_dict(lock.get("packages"))
    if packages is None:
        raise SetupError("site/bun.lock has no `packages` object")
    mismatches: list[str] = []
    for key, entry in packages.items():
        wanted = locked_version(entry)
        if wanted is None:
            continue
        have = installed_version(install_path(node_modules, key))
        if have is not None and have != wanted:
            mismatches.append(f"{key} {have} (bun.lock has {wanted})")
    if mismatches:
        listed = "; ".join(mismatches[:MAX_LISTED])
        more = len(mismatches) - MAX_LISTED
        suffix = f"; and {more} more" if more > 0 else ""
        problems.append(f"site/node_modules has {listed}{suffix}.")
    return problems


def uv_check_command(python: str) -> list[str]:
    """The `uv sync` of `py-install-frozen` with `python`, changing nothing and fetching nothing."""
    return [*UV_SYNC, "--python", python, "--check", "--offline"]


def python_version(python: str) -> str:
    """The version of the interpreter at `python`, such as `3.14.10`."""
    try:
        result = subprocess.run(
            [python, "-c", "import platform; print(platform.python_version())"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise SetupError(f"can't run {python}: {error}") from error
    return result.stdout.strip()


def venv_version(venv: Path) -> str | None:
    """The `version_info` in venv/pyvenv.cfg, None when the file or the key is missing."""
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise SetupError(f"can't read {venv / 'pyvenv.cfg'}: {error}") from error
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "version_info":
            return value.strip()
    return None


def python_problems(project: Path, python: str | None) -> list[str]:
    """Each way project/.venv differs from uv.lock and `python`, empty when it matches.

    `python` is the absolute path of the pinned interpreter, None when no
    `python3` is on PATH. The interpreter is compared by version first,
    because `uv sync --check` reports a .venv to replace only when it would
    also install a package, and passes for a project without packages.
    """
    if python is None:
        raise SetupError("no python3 on PATH, so .venv can't be compared with the pin")
    have = venv_version(project / ".venv")
    if have is None:
        return [".venv is missing."]
    wanted = python_version(python)
    if have != wanted:
        return [f".venv has Python {have}, and the pinned python3 is {wanted}."]
    command = uv_check_command(python)
    try:
        result = subprocess.run(command, cwd=project, capture_output=True, text=True, check=False)
    except OSError as error:
        raise SetupError(f"can't run uv: {error}") from error
    if result.returncode == 0:
        return []
    output = (result.stdout + result.stderr).strip()
    joined = " ".join(command)
    return [f".venv does not match uv.lock. `{joined}` said:\n{output}"]


def main(argv: Sequence[str], root: Path) -> int:
    if len(argv) != 1 or argv[0] not in ("node", "python"):
        print("usage: check_setup.py node|python", file=sys.stderr)
        return 2
    try:
        if argv[0] == "node":
            problems = node_problems(root / "site")
        else:
            problems = python_problems(root, shutil.which("python3"))
    except SetupError as error:
        problems = [str(error)]
    if not problems:
        return 0
    for problem in problems:
        print(problem, file=sys.stderr)
    print(SETUP_HINT, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], Path(__file__).resolve().parent.parent))
