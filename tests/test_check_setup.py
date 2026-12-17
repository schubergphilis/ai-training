"""Tests for scripts/check_setup.py, behind `require-setup` and `require-py-setup` (#824).

The Node tests build a small site/ with a bun.lock and a node_modules tree
in a temporary directory. The Python tests run the real `uv` against a
temporary project that needs one package from a wheel the test writes, so
uv needs no network, and build its .venv with the two interpreters that
.mise.toml pins (`python3` and `python3.9`), which `mise run py-test` puts
on PATH.
"""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import check_setup
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

LOCK = """{
  "lockfileVersion": 2,
  "workspaces": {
    "": {
      "name": "site",
      "dependencies": {
        "astro": "7.4.14",
      },
      "devDependencies": {
        "@commitlint/cli": "21.3.0",
        "cspell": "10.7.0",
      },
    },
  },
  "packages": {
    "astro": ["astro@7.4.14", "", {
      "dependencies": { "yargs": "^18", "@img/sharp-linux-arm": "1" },
      "optionalDependencies": { "@img/sharp-darwin-arm64": "1", "opt-plain": "1" } }, "a"],

    "@commitlint/cli": ["@commitlint/cli@21.3.0", "", { "dependencies": { "yargs": "^17" } }, "b"],

    "cspell": ["cspell@10.7.0", "", {
      "peerDependencies": { "typescript": "6", "maybe-peer": "1" },
      "optionalPeers": ["maybe-peer"] }, "c"],

    "yargs": ["yargs@18.2.0", "", {}, "d"],

    "@commitlint/cli/yargs": ["yargs@17.7.2", "", {}, "e"],

    "typescript": ["typescript@6.0.3", "", {}, "f"],

    "maybe-peer": ["maybe-peer@1.0.0", "", {}, "g"],

    "opt-plain": ["opt-plain@1.0.0", "", {}, "h"],

    "@img/sharp-darwin-arm64": ["@img/sharp-darwin-arm64@1.0.0", "", {
      "dependencies": { "@img/sharp-wasm32": "1" }, "os": "darwin" }, "i"],

    "@img/sharp-linux-arm": ["@img/sharp-linux-arm@1.0.0", "", {
      "os": "linux", "cpu": "arm" }, "j"],

    "@img/sharp-wasm32": ["@img/sharp-wasm32@1.0.0", "", {}, "k"],

    "orphan": ["orphan@1.0.0", "", {}, "l"],

    "from-git": ["from-git@github:owner/repo#abc", {}, "abc"],
  },
}
"""

INSTALLED = {
    "astro": "7.4.14",
    "@commitlint/cli": "21.3.0",
    "cspell": "10.7.0",
    "yargs": "18.2.0",
    "@commitlint/cli/node_modules/yargs": "17.7.2",
    "typescript": "6.0.3",
    "from-git": "0.0.1",
}


def install(node_modules: Path, path: str, version: str) -> None:
    package_dir = node_modules / path
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "package.json").write_text(
        json.dumps({"name": path.rsplit("node_modules/", 1)[-1], "version": version}),
        encoding="utf-8",
    )


def write_bin(path: Path, mode: int = 0o755) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(mode)


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A site/ whose node_modules matches its bun.lock."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "bun.lock").write_text(LOCK, encoding="utf-8")
    node_modules = site / "node_modules"
    for path, version in INSTALLED.items():
        install(node_modules, path, version)
    for name in check_setup.NODE_BINS:
        write_bin(node_modules / ".bin" / name)
    return site


def edit_lock(site: Path, old: str, new: str) -> None:
    lock = site / "bun.lock"
    text = lock.read_text(encoding="utf-8")
    assert old in text
    lock.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize(
    ("key", "path"),
    [
        ("yargs", "yargs"),
        ("@astrojs/check", "@astrojs/check"),
        ("@astrojs/check/yargs", "@astrojs/check/node_modules/yargs"),
        ("yargs/string-width", "yargs/node_modules/string-width"),
        ("a/@emnapi/core/@emnapi/wasi", "a/node_modules/@emnapi/core/node_modules/@emnapi/wasi"),
    ],
)
def test_install_path_follows_the_bun_lock_key(key: str, path: str) -> None:
    assert check_setup.install_path(Path("nm"), key) == Path("nm") / path


RESOLVE_PACKAGES: dict[str, object] = {"a": 1, "b": 1, "a/b": 1, "@s/c": 1, "@s/c/@s/d": 1}


@pytest.mark.parametrize(
    ("parent", "name", "key"),
    [
        ("", "a", "a"),
        ("a", "b", "a/b"),
        ("@s/c", "b", "b"),
        ("@s/c", "@s/d", "@s/c/@s/d"),
        ("@s/c/@s/d", "a", "a"),
        ("a/b", "b", "a/b"),
        ("a", "missing", None),
    ],
)
def test_resolve_walks_up_the_keys_like_node(parent: str, name: str, key: str | None) -> None:
    assert check_setup.resolve(RESOLVE_PACKAGES, parent, name) == key


EMPTY: dict[str, object] = {}
META: dict[str, object] = {"os": "darwin"}
LOCKED_VERSIONS: list[tuple[object, str | None]] = [
    (["cspell@10.7.0", "", EMPTY, "sha"], "10.7.0"),
    (["@commitlint/cli@21.3.0", "", EMPTY, "sha"], "21.3.0"),
    (["from-git@github:owner/repo#abc", EMPTY, "abc"], None),
    (["@scope/no-version"], None),
    (["name@"], None),
    ([], None),
    ([1], None),
    ("cspell@10.7.0", None),
]


@pytest.mark.parametrize(("entry", "version"), LOCKED_VERSIONS)
def test_locked_version_reads_registry_versions_only(entry: object, version: str | None) -> None:
    assert check_setup.locked_version(entry) == version


def test_entry_fields_finds_the_metadata_of_npm_and_git_entries() -> None:
    assert check_setup.entry_fields(["a@1.0.0", "", META, "sha"]) == ("a@1.0.0", META)
    assert check_setup.entry_fields(["a@github:o/r#c", META, "c"]) == ("a@github:o/r#c", META)
    assert check_setup.entry_fields(["a@1.0.0"]) == ("a@1.0.0", {})
    assert check_setup.entry_fields("a@1.0.0") == ("", {})


def messages(site: Path) -> list[str]:
    return [problem.message for problem in check_setup.node_problems(site)]


def test_a_matching_node_modules_passes(site: Path) -> None:
    assert messages(site) == []


def test_a_missing_node_modules_fails(site: Path) -> None:
    shutil.rmtree(site / "node_modules")
    assert messages(site) == ["site/node_modules is missing."]


def test_an_old_version_fails_and_names_both_versions(site: Path) -> None:
    install(site / "node_modules", "cspell", "10.6.0")
    assert messages(site) == ["site/node_modules has cspell 10.6.0 (bun.lock has 10.7.0)."]


def test_an_old_nested_version_fails(site: Path) -> None:
    install(site / "node_modules", "@commitlint/cli/node_modules/yargs", "17.7.1")
    assert messages(site) == [
        "site/node_modules has @commitlint/cli/yargs 17.7.1 (bun.lock has 17.7.2)."
    ]


@pytest.mark.parametrize(
    ("removed", "key"),
    [
        ("@commitlint", "@commitlint/cli"),
        ("yargs", "yargs"),
        ("@commitlint/cli/node_modules/yargs", "@commitlint/cli/yargs"),
        ("typescript", "typescript"),
    ],
)
def test_a_missing_required_package_fails(site: Path, removed: str, key: str) -> None:
    shutil.rmtree(site / "node_modules" / removed)
    assert messages(site) == [f"site/node_modules lacks {key}."]


def test_a_root_dependency_without_a_lock_entry_names_site_install(site: Path) -> None:
    edit_lock(site, '"cspell": "10.7.0",\n      },', '"cspell": "10.7.0",\n "gone": "1",\n      },')
    assert check_setup.node_problems(site) == [
        check_setup.Problem(
            "site/bun.lock has no entry for the site -> gone.", check_setup.BUN_LOCK_HINT
        )
    ]


def test_a_dependency_without_a_lock_entry_names_site_install(site: Path) -> None:
    edit_lock(site, '"yargs": "^17" }', '"yargs": "^17", "gone": "1" }')
    [problem] = check_setup.node_problems(site)
    assert problem.message == "site/bun.lock has no entry for @commitlint/cli -> gone."
    assert problem.fix == check_setup.BUN_LOCK_HINT
    assert "mise run site-install" in problem.fix


def test_a_peer_or_optional_dependency_without_a_lock_entry_passes(site: Path) -> None:
    edit_lock(site, '"maybe-peer": "1" }', '"maybe-peer": "1", "no-provider": "1" }')
    edit_lock(site, '"opt-plain": "1" } }', '"opt-plain": "1", "elsewhere": "1" } }')
    assert messages(site) == []


def test_the_isolated_layout_stops_with_its_own_fix(site: Path) -> None:
    (site / "node_modules" / ".bun" / "yargs@18.2.0").mkdir(parents=True)
    assert check_setup.node_problems(site) == [
        check_setup.Problem(
            "site/node_modules has bun's isolated layout (site/node_modules/.bun), "
            "and this check reads the hoisted one.",
            "Remove site/node_modules and run 'mise run setup'.",
        )
    ]


def test_the_site_pins_the_hoisted_layout() -> None:
    config = tomllib.loads((REPO_ROOT / "site" / "bunfig.toml").read_text(encoding="utf-8"))
    assert config["install"]["linker"] == "hoisted"


def test_optional_platform_and_unreached_packages_may_be_absent(site: Path) -> None:
    node_modules = site / "node_modules"
    for name in ("maybe-peer", "opt-plain", "@img", "orphan"):
        assert not (node_modules / name).exists()
    assert messages(site) == []


# The walk takes the root dependencies last to first: cspell, then
# @commitlint/cli, then astro, which has opt-plain as optional.
CSPELL_META = '"optionalPeers": ["maybe-peer"] }'
COMMITLINT_META = '{ "dependencies": { "yargs": "^17" } }'


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # The required edge from cspell comes before astro's optional one.
        (CSPELL_META, '"optionalPeers": ["maybe-peer"], "dependencies": { "opt-plain": "1" } }'),
        # An optional edge from cspell comes before the required one from
        # @commitlint/cli, so the walk visits opt-plain a second time.
        (
            CSPELL_META,
            '"optionalPeers": ["maybe-peer"], "optionalDependencies": { "opt-plain": "1" } }',
        ),
    ],
)
def test_a_package_that_one_parent_requires_fails_even_when_another_has_it_optional(
    site: Path, old: str, new: str
) -> None:
    edit_lock(site, old, new)
    if "optionalDependencies" in new:
        edit_lock(site, COMMITLINT_META, '{ "dependencies": { "yargs": "^17", "opt-plain": "1" } }')
    assert messages(site) == ["site/node_modules lacks opt-plain."]


def test_a_missing_bin_link_fails(site: Path) -> None:
    (site / "node_modules" / ".bin" / "cspell").unlink()
    assert messages(site) == ["site/node_modules/.bin lacks an executable cspell."]


def test_a_bin_that_is_not_executable_fails(site: Path) -> None:
    (site / "node_modules" / ".bin" / "astro").chmod(0o644)
    assert messages(site) == ["site/node_modules/.bin lacks an executable astro."]


def test_a_long_list_of_mismatches_is_cut_with_a_count(site: Path) -> None:
    packages: dict[str, list[object]] = {
        f"p{index}": [f"p{index}@2.0.0", "", {}, "sha"] for index in range(8)
    }
    lock: dict[str, object] = {"workspaces": {"": {}}, "packages": packages}
    (site / "bun.lock").write_text(json.dumps(lock), encoding="utf-8")
    for index in range(8):
        install(site / "node_modules", f"p{index}", "1.0.0")
    [problem] = messages(site)
    assert problem.startswith("site/node_modules has p0 1.0.0 (bun.lock has 2.0.0), ")
    assert "p4 1.0.0" in problem
    assert "p5" not in problem
    assert problem.endswith(" and 3 more.")


@pytest.mark.parametrize(
    ("lock", "message"),
    [
        ("{ not json", "can't parse"),
        ("[]", "is not a JSON object"),
        ('{"packages": {}}', "no `workspaces` object"),
        ('{"workspaces": {}, "packages": {}}', "no root workspace"),
        ('{"workspaces": {"": {}}}', "no `packages` object"),
    ],
)
def test_a_bad_lock_raises(site: Path, lock: str, message: str) -> None:
    (site / "bun.lock").write_text(lock, encoding="utf-8")
    with pytest.raises(check_setup.SetupError, match=message):
        check_setup.node_problems(site)


def test_a_missing_lock_raises(site: Path) -> None:
    (site / "bun.lock").unlink()
    with pytest.raises(check_setup.SetupError, match="can't read"):
        check_setup.node_problems(site)


def test_an_unreadable_package_json_raises(site: Path) -> None:
    (site / "node_modules" / "yargs" / "package.json").write_text("{", encoding="utf-8")
    with pytest.raises(check_setup.SetupError, match="can't read"):
        check_setup.node_problems(site)


@pytest.mark.parametrize("manifest", ["[]", "{}"])
def test_a_package_json_without_a_version_counts_as_not_installed(
    site: Path, manifest: str
) -> None:
    (site / "node_modules" / "yargs" / "package.json").write_text(manifest, encoding="utf-8")
    assert messages(site) == ["site/node_modules lacks yargs."]


def test_the_repo_site_lock_parses() -> None:
    lock = check_setup.read_bun_lock(REPO_ROOT / "site" / "bun.lock")
    assert "cspell" in check_setup.root_dependencies(lock)


def interpreter(name: str) -> str:
    path = shutil.which(name)
    assert path is not None, f"{name} is not on PATH: run the tests with `mise run py-test`"
    return path


def uv_env() -> dict[str, str]:
    """The environment without the repo's own .venv, which `uv run` sets."""
    return {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}


def make_wheel(wheels: Path, version: str) -> None:
    """Write a pure-Python wheel of the package `tiny` at `version` into `wheels`.

    The layout follows the binary distribution format
    (https://packaging.python.org/en/latest/specifications/binary-distribution-format/).
    """
    dist_info = f"tiny-{version}.dist-info"
    files = {
        "tiny/__init__.py": f'VERSION = "{version}"\n',
        f"{dist_info}/METADATA": f"Metadata-Version: 2.1\nName: tiny\nVersion: {version}\n",
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record: list[str] = []
    for name, text in files.items():
        data = text.encode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record.append(f"{name},sha256={digest},{len(data)}")
    record.append(f"{dist_info}/RECORD,,")
    files[f"{dist_info}/RECORD"] = "\n".join(record) + "\n"
    wheels.mkdir(exist_ok=True)
    with zipfile.ZipFile(wheels / f"tiny-{version}-py3-none-any.whl", "w") as wheel:
        for name, text in files.items():
            wheel.writestr(name, text)


def write_pyproject(project: Path, version: str) -> None:
    """A project that needs tiny==`version` from the local wheels/ directory only."""
    (project / "pyproject.toml").write_text(
        '[project]\nname = "p"\nversion = "0"\nrequires-python = ">=3.9"\n'
        f'dependencies = ["tiny=={version}"]\n\n'
        '[tool.uv]\npackage = false\nno-index = true\nfind-links = ["wheels"]\n',
        encoding="utf-8",
    )


def uv(project: Path, *args: str) -> None:
    subprocess.run(["uv", *args, "--offline", "-q"], cwd=project, check=True, env=uv_env())


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A uv project locked to tiny 1.0 from a local wheel, so uv needs no network."""
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    make_wheel(tmp_path / "wheels", "1.0")
    make_wheel(tmp_path / "wheels", "2.0")
    write_pyproject(tmp_path, "1.0")
    uv(tmp_path, "lock")
    return tmp_path


def build_venv(project: Path, python: str) -> None:
    uv(project, *check_setup.UV_SYNC[1:], "--python", python)


def py_messages(project: Path, python: str | None) -> list[str]:
    return [problem.message for problem in check_setup.python_problems(project, python, ())]


def test_a_venv_from_the_pinned_python_passes(project: Path) -> None:
    python = interpreter("python3")
    build_venv(project, python)
    assert check_setup.python_problems(project, python, ()) == []


def test_a_venv_from_another_python_fails(project: Path) -> None:
    build_venv(project, interpreter("python3.9"))
    python = interpreter("python3")
    old = check_setup.python_version(project / ".venv" / "bin" / "python")
    assert old is not None
    assert old.startswith("3.9.")
    pinned = check_setup.python_version(python)
    assert py_messages(project, python) == [
        f".venv has Python {old}, and the pinned python3 is {pinned}."
    ]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        # The stdlib venv module writes `version`, without `version_info`.
        ("version", "{version}"),
        # virtualenv writes `version_info` with the release level.
        ("version_info", "{version}.final.0"),
    ],
)
def test_the_pyvenv_cfg_format_does_not_matter(project: Path, key: str, value: str) -> None:
    python = interpreter("python3")
    build_venv(project, python)
    version = check_setup.python_version(python)
    assert version is not None
    config = project / ".venv" / "pyvenv.cfg"
    lines = [
        line
        for line in config.read_text(encoding="utf-8").splitlines()
        if not line.startswith(("version", "version_info"))
    ]
    lines.append(f"{key} = {value.format(version=version)}")
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert py_messages(project, python) == []


def test_a_venv_behind_a_pulled_lock_bump_fails(project: Path) -> None:
    python = interpreter("python3")
    build_venv(project, python)
    # What a pull brings: pyproject.toml and uv.lock both on tiny 2.0.
    write_pyproject(project, "2.0")
    uv(project, "lock")
    [problem] = check_setup.python_problems(project, python, ())
    assert problem.fix == check_setup.SETUP_HINT
    assert problem.message.startswith(".venv differs from uv.lock. `uv sync --all-groups --locked")
    assert "--check --offline` said:" in problem.message
    assert "tiny==2.0" in problem.message


def test_a_missing_venv_fails(project: Path) -> None:
    assert py_messages(project, interpreter("python3")) == [".venv is missing."]


def test_a_venv_whose_python_does_not_run_says_to_remove_it(project: Path) -> None:
    build_venv(project, interpreter("python3"))
    (project / ".venv" / "bin" / "python").unlink()
    [problem] = check_setup.python_problems(project, interpreter("python3"), ())
    assert problem.message.endswith(".venv/bin/python doesn't run.")
    assert problem.fix == "Remove .venv and run 'mise run setup'."


def test_a_lock_that_differs_from_the_project_names_py_install(project: Path) -> None:
    build_venv(project, interpreter("python3"))
    write_pyproject(project, "2.0")
    [problem] = check_setup.python_problems(project, interpreter("python3"), ())
    assert problem.message.startswith("`uv lock --check --offline` said:")
    assert problem.fix == check_setup.RELOCK_HINT
    assert "mise run py-install" in problem.fix


def test_another_uv_lock_failure_shows_uv_and_a_neutral_hint(project: Path) -> None:
    pyproject = project / "pyproject.toml"
    pyproject.write_text(pyproject.read_text(encoding="utf-8") + "garbage[\n", encoding="utf-8")
    [problem] = check_setup.python_problems(project, interpreter("python3"), ())
    assert problem.message.startswith("`uv lock --check --offline` said:")
    assert "pyproject.toml" in problem.message
    assert problem.fix == check_setup.UV_FAILED_HINT


def test_a_package_missing_from_the_offline_cache_gets_the_neutral_hint(project: Path) -> None:
    write_pyproject(project, "3.0")
    [problem] = check_setup.python_problems(project, interpreter("python3"), ())
    assert "tiny" in problem.message
    assert problem.fix == check_setup.UV_FAILED_HINT


def test_a_missing_or_non_executable_hook_bin_fails(project: Path) -> None:
    python = interpreter("python3")
    build_venv(project, python)
    bin_dir = project / ".venv" / "bin"
    write_bin(bin_dir / "ruff")
    write_bin(bin_dir / "mdformat", 0o644)
    problems = check_setup.python_problems(project, python, ("mdformat", "ruff", "other"))
    assert [problem.message for problem in problems] == [
        ".venv/bin lacks an executable mdformat, other."
    ]


def test_an_unrunnable_pinned_python_raises(project: Path) -> None:
    build_venv(project, interpreter("python3"))
    with pytest.raises(check_setup.SetupError, match="can't run"):
        check_setup.python_problems(project, str(project / "no-such-python"))


def test_no_python3_on_path_raises(project: Path) -> None:
    with pytest.raises(check_setup.SetupError, match="no python3 on PATH"):
        check_setup.python_problems(project, None)


def test_a_missing_uv_raises(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_setup, "UV_LOCK_CHECK", [str(project / "no-such-uv")])
    with pytest.raises(check_setup.SetupError, match="can't run uv"):
        check_setup.python_problems(project, interpreter("python3"))


def test_main_rejects_a_wrong_argument(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_setup.main([], tmp_path) == 2
    assert check_setup.main(["ruby"], tmp_path) == 2
    assert "usage" in capsys.readouterr().err


def test_main_passes_quietly(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_setup.main(["node"], site.parent) == 0
    assert capsys.readouterr().err == ""


def test_main_names_setup_once_on_failure(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    install(site / "node_modules", "cspell", "10.6.0")
    (site / "node_modules" / ".bin" / "astro").unlink()
    assert check_setup.main(["node"], site.parent) == 1
    err = capsys.readouterr().err
    assert "cspell 10.6.0" in err
    assert "lacks an executable astro" in err
    assert err.endswith("Run 'mise run setup' first.\n")
    assert err.count("mise run setup") == 1


def test_main_reports_a_bad_lock(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (site / "bun.lock").write_text("[]", encoding="utf-8")
    assert check_setup.main(["node"], site.parent) == 1
    assert "is not a JSON object" in capsys.readouterr().err


def test_main_checks_python(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_pyproject(project, "2.0")
    assert check_setup.main(["python"], project) == 1
    assert capsys.readouterr().err.endswith(check_setup.RELOCK_HINT + "\n")


def mise_tasks() -> dict[str, dict[str, object]]:
    config = tomllib.loads((REPO_ROOT / ".mise.toml").read_text(encoding="utf-8"))
    return config["tasks"]


def test_the_require_tasks_run_this_script() -> None:
    tasks = mise_tasks()
    assert tasks["require-setup"]["run"] == "scripts/check_setup.py node"
    assert tasks["require-py-setup"]["run"] == "scripts/check_setup.py python"


def test_the_py_install_tasks_sync_like_the_check() -> None:
    python = ' --python "$(command -v python3)"'
    frozen = " ".join(check_setup.UV_SYNC) + python
    tasks = mise_tasks()
    assert tasks["py-install-frozen"]["run"] == frozen
    assert tasks["py-install"]["run"] == frozen.replace(" --locked", "")
