#!/usr/bin/env python3
"""Check that the installed tools match the lock files (#824).

Usage: scripts/check_setup.py node|python

The prek hooks run mdformat and ruff from .venv, and markdownlint,
commitlint and cspell from site/node_modules (prek.toml header). After a
pull of a lock bump those installs still hold the old tools until
`mise run setup` runs again, so a local `lint` could pass with a tool that
CI no longer runs. `require-setup` and `require-py-setup` in .mise.toml run
this script, and it stops with the task that fixes the install instead.
Neither check uses the network.

- `node` compares site/node_modules with site/bun.lock:
  - Every package that is installed at a path bun.lock names must have the
    version bun.lock records.
  - Every package that bun.lock reaches from the site's dependencies
    through `dependencies` and required `peerDependencies` must be
    installed. A package reached only through `optionalDependencies` or an
    optional peer may be absent, and so may a package with `os`, `cpu` or
    `libc` in its entry: bun leaves those out on other platforms.
  - The hook and site binaries in node_modules/.bin must be executable.
- `python` compares .venv with uv.lock and the pinned `python3`:
  - `uv lock --check --offline` first, because a uv.lock that differs from
    pyproject.toml needs `mise run py-install`, which `setup` can't replace.
  - The version of .venv/bin/python against the version of the `python3`
    on PATH, which is the first `python` entry of .mise.toml [tools].
  - `uv sync` with the flags of `py-install-frozen` plus `--check
    --offline`, which reports a package that differs from uv.lock.
  - The hook binaries in .venv/bin must be executable.

The interpreter needs its own comparison. A .venv built with 3.14.8 ran the
tests after the pin moved to 3.14.10, because `uv sync` without `--python`
keeps any .venv that satisfies `requires-python`, and with the bare name
`python3` uv accepts the .venv's own interpreter ("Discovery of Python
versions", https://docs.astral.sh/uv/concepts/python-versions/). With an
absolute path uv 0.13.13 reports the .venv only when packages would change,
and `--check` passes for a project without packages. `py-install-frozen`
and this check both pass `--python` with the absolute path, so they agree
on the interpreter.

Exit codes: 0 when the install matches, 1 with the reasons on stderr, 2
for a wrong argument.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, cast

SETUP_HINT = "Run 'mise run setup' first."
RELOCK_HINT = (
    "uv.lock differs from pyproject.toml, so 'mise run setup' can't fix it. Run "
    "'mise run py-install' to update uv.lock, and commit it with pyproject.toml."
)

# The binaries the site tasks and the prek hooks run by name, so a missing
# link fails here instead of as "Script not found" from bun.
NODE_BINS = ("astro", "cspell", "markdownlint-cli2", "commitlint")

# The binaries the prek hooks run from .venv/bin (prek.toml).
PY_HOOK_BINS = ("mdformat", "ruff")

# The `uv sync` of `py-install-frozen` in .mise.toml, which adds
# `--python "$(command -v python3)"`. `py-install` runs the same without
# `--locked`. tests/test_check_setup.py checks that both tasks run that.
UV_SYNC = ["uv", "sync", "--all-groups", "--locked"]
UV_LOCK_CHECK = ["uv", "lock", "--check", "--offline"]

# How many packages a message lists before it gives a count.
MAX_LISTED = 5

# A comma right before a closing bracket. bun.lock is JSONC with trailing
# commas (https://bun.com/blog/bun-lock-text-lockfile, "the bun.lock file
# is JSONC (like tsconfig.json)"), which `json` rejects. bun.lock has no
# comments, and no string in it holds `,}` or `,]` (package names,
# versions, paths and base64 hashes).
TRAILING_COMMA = re.compile(r",(\s*[}\]])")

# The fields of a bun.lock entry that make bun skip it on another platform.
PLATFORM_FIELDS = ("os", "cpu", "libc")

# How bun.lock keys are built and resolved: the writer joins the parent's
# key and the dependency name with `/`, and `find_resolution` looks a
# dependency up at `<parent key>/<name>` and then at each shorter parent
# key, down to `<name>`, the way Node looks in each node_modules up the tree.
# https://github.com/oven-sh/bun/blob/75201376c9c1d516d53449435f265a12101d7a6c/src/install/lockfile/bun.lock.rs
# (the `pkg_key_buf` writer and `fn find_resolution`).


class SetupError(Exception):
    """The install or its lock file can't be read."""


class Problem(NamedTuple):
    """One way the install differs, with the command that fixes it."""

    message: str
    fix: str = SETUP_HINT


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


def is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def listed(names: Sequence[str]) -> str:
    """`names` joined with commas, cut after MAX_LISTED with a count."""
    shown = ", ".join(names[:MAX_LISTED])
    more = len(names) - MAX_LISTED
    return f"{shown} and {more} more" if more > 0 else shown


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


def key_names(key: str) -> list[str]:
    """The package names in a bun.lock key: `@a/b/c` is `@a/b` then `c`."""
    segments = key.split("/")
    names: list[str] = []
    index = 0
    while index < len(segments):
        if segments[index].startswith("@") and index + 1 < len(segments):
            names.append(f"{segments[index]}/{segments[index + 1]}")
            index += 2
        else:
            names.append(segments[index])
            index += 1
    return names


def install_path(node_modules: Path, key: str) -> Path:
    """The directory bun installs the bun.lock package `key` in.

    `yargs` is node_modules/yargs, and `@astrojs/check/yargs` is
    node_modules/@astrojs/check/node_modules/yargs.
    """
    path = node_modules
    for index, name in enumerate(key_names(key)):
        if index > 0:
            path = path / "node_modules"
        path = path / name
    return path


def resolve(packages: dict[str, object], parent: str, name: str) -> str | None:
    """The bun.lock key that `name` resolves to from the package at key `parent`.

    `parent` is "" for the root workspace. None when bun.lock has no entry.
    """
    names = key_names(parent) if parent else []
    while True:
        key = "/".join([*names, name])
        if key in packages:
            return key
        if not names:
            return None
        names.pop()


def entry_fields(entry: object) -> tuple[str, dict[str, object]]:
    """The `name@source` string and the metadata object of a bun.lock entry.

    An npm entry is `[name@version, registry, metadata, integrity]`, and a
    git entry `[name@github:..., metadata, commit]`, so the metadata is the
    first object after the first field.
    """
    fields = as_list(entry) or []
    first = fields[0] if fields and isinstance(fields[0], str) else ""
    for field in fields[1:]:
        metadata = as_dict(field)
        if metadata is not None:
            return first, metadata
    return first, {}


def locked_version(entry: object) -> str | None:
    """The registry version of a bun.lock `packages` entry, or None for any other source.

    An entry starts with `name@version`. A git, tarball or workspace source
    has a `:` after the `@`, as in `uWebSockets.js@github:...` in
    https://bun.com/blog/bun-lock-text-lockfile, and no version to compare.
    """
    first, _ = entry_fields(entry)
    if "@" not in first.lstrip("@"):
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


def root_dependencies(lock: dict[str, object]) -> list[str]:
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


def dependency_edges(metadata: dict[str, object]) -> list[tuple[str, bool]]:
    """Each dependency name in an entry's metadata, with True when it is required."""
    optional_peers = {str(name) for name in as_list(metadata.get("optionalPeers")) or []}
    edges: list[tuple[str, bool]] = []
    edges.extend((name, True) for name in as_dict(metadata.get("dependencies")) or {})
    edges.extend((name, False) for name in as_dict(metadata.get("optionalDependencies")) or {})
    edges.extend(
        (name, name not in optional_peers)
        for name in as_dict(metadata.get("peerDependencies")) or {}
    )
    return edges


def missing_packages(
    lock: dict[str, object], packages: dict[str, object], node_modules: Path
) -> list[str]:
    """The bun.lock keys that a required dependency reaches but that are not installed."""
    missing: list[str] = []
    # Key -> whether a required edge reached it. A key reached first through
    # an optional edge is visited again when a required edge reaches it.
    seen: dict[str, bool] = {}
    queue: list[tuple[str, bool]] = []
    for name in root_dependencies(lock):
        key = resolve(packages, "", name)
        if key is None:
            missing.append(name)
        else:
            queue.append((key, True))
    while queue:
        key, required = queue.pop()
        if key in seen and (seen[key] or not required):
            continue
        seen[key] = required
        _, metadata = entry_fields(packages[key])
        if installed_version(install_path(node_modules, key)) is None:
            platform_only = any(field in metadata for field in PLATFORM_FIELDS)
            if required and not platform_only:
                missing.append(key)
            continue
        for name, edge_required in dependency_edges(metadata):
            child = resolve(packages, key, name)
            if child is not None:
                queue.append((child, edge_required))
    return sorted(set(missing))


def node_problems(site: Path) -> list[Problem]:
    """Each way site/node_modules differs from site/bun.lock, empty when it matches."""
    node_modules = site / "node_modules"
    if not node_modules.is_dir():
        return [Problem("site/node_modules is missing.")]
    lock = read_bun_lock(site / "bun.lock")
    packages = as_dict(lock.get("packages"))
    if packages is None:
        raise SetupError("site/bun.lock has no `packages` object")
    problems: list[Problem] = []
    missing = missing_packages(lock, packages, node_modules)
    if missing:
        problems.append(Problem(f"site/node_modules lacks {listed(missing)}."))
    bins = [name for name in NODE_BINS if not is_executable(node_modules / ".bin" / name)]
    if bins:
        problems.append(Problem(f"site/node_modules/.bin lacks an executable {', '.join(bins)}."))
    mismatches: list[str] = []
    for key, entry in packages.items():
        wanted = locked_version(entry)
        if wanted is None:
            continue
        have = installed_version(install_path(node_modules, key))
        if have is not None and have != wanted:
            mismatches.append(f"{key} {have} (bun.lock has {wanted})")
    if mismatches:
        problems.append(Problem(f"site/node_modules has {listed(mismatches)}."))
    return problems


def uv_check_command(python: str) -> list[str]:
    """The `uv sync` of `py-install-frozen` with `python`, changing nothing and fetching nothing."""
    return [*UV_SYNC, "--python", python, "--check", "--offline"]


def python_version(python: str | Path) -> str | None:
    """The version of the interpreter at `python`, such as `3.14.10`, None when it doesn't run."""
    try:
        result = subprocess.run(
            [str(python), "-c", "import platform; print(platform.python_version())"],
            capture_output=True,
            text=True,
            check=True,
        )
    except OSError, subprocess.CalledProcessError:
        return None
    return result.stdout.strip() or None


def run_uv(command: list[str], project: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, cwd=project, capture_output=True, text=True, check=False)
    except OSError as error:
        raise SetupError(f"can't run uv: {error}") from error


def uv_output(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stdout + result.stderr).strip()


def python_problems(
    project: Path, python: str | None, hook_bins: Sequence[str] = PY_HOOK_BINS
) -> list[Problem]:
    """Each way project/.venv differs from uv.lock and `python`, empty when it matches.

    `python` is the absolute path of the pinned interpreter, None when no
    `python3` is on PATH.
    """
    if python is None:
        raise SetupError("no python3 on PATH, so .venv can't be compared with the pin")
    lock = run_uv(UV_LOCK_CHECK, project)
    if lock.returncode != 0:
        joined = " ".join(UV_LOCK_CHECK)
        return [Problem(f"`{joined}` said:\n{uv_output(lock)}", RELOCK_HINT)]
    venv = project / ".venv"
    if not venv.is_dir():
        return [Problem(".venv is missing.")]
    venv_python = venv / "bin" / "python"
    have = python_version(venv_python)
    if have is None:
        return [Problem(f"{venv_python} doesn't run.", "Remove .venv and run 'mise run setup'.")]
    wanted = python_version(python)
    if wanted is None:
        raise SetupError(f"can't run {python}")
    if have != wanted:
        return [Problem(f".venv has Python {have}, and the pinned python3 is {wanted}.")]
    command = uv_check_command(python)
    sync = run_uv(command, project)
    problems: list[Problem] = []
    if sync.returncode != 0:
        joined = " ".join(command)
        problems.append(Problem(f".venv differs from uv.lock. `{joined}` said:\n{uv_output(sync)}"))
    bins = [name for name in hook_bins if not is_executable(venv / "bin" / name)]
    if bins:
        problems.append(Problem(f".venv/bin lacks an executable {', '.join(bins)}."))
    return problems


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
        problems = [Problem(str(error))]
    if not problems:
        return 0
    for problem in problems:
        print(problem.message, file=sys.stderr)
    for fix in dict.fromkeys(problem.fix for problem in problems):
        print(fix, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], Path(__file__).resolve().parent.parent))
