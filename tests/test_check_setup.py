"""Tests for scripts/check_setup.py, behind `require-setup` and `require-py-setup` (#824).

The Node tests build a small site/ with a bun.lock and a node_modules tree
in a temporary directory. The Python tests run the real `uv` against a
temporary project with no dependencies, so uv needs no network, and build
its .venv with the two interpreters that .mise.toml pins (`python3` and
`python3.9`), which `mise run py-test` puts on PATH.
"""

import json
import os
import shutil
import subprocess
import tomllib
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
    "astro": ["astro@7.4.14", "", {}, "sha512-a"],

    "@commitlint/cli": ["@commitlint/cli@21.3.0", "", {}, "sha512-b"],

    "cspell": ["cspell@10.7.0", "", {}, "sha512-c"],

    "yargs": ["yargs@18.2.0", "", {}, "sha512-d"],

    "@commitlint/cli/yargs": ["yargs@17.7.2", "", {}, "sha512-e"],

    "@img/sharp-darwin-arm64": ["@img/sharp-darwin-arm64@0.35.6", "", { "os": "darwin" }, "x"],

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
    "from-git": "0.0.1",
}


def install(node_modules: Path, path: str, version: str) -> None:
    package_dir = node_modules / path
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "package.json").write_text(
        json.dumps({"name": path.rsplit("node_modules/", 1)[-1], "version": version}),
        encoding="utf-8",
    )


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A site/ whose node_modules matches its bun.lock."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "bun.lock").write_text(LOCK, encoding="utf-8")
    node_modules = site / "node_modules"
    for path, version in INSTALLED.items():
        install(node_modules, path, version)
    (node_modules / ".bin").mkdir()
    for name in ("astro", "cspell"):
        (node_modules / ".bin" / name).write_text("#!/bin/sh\n", encoding="utf-8")
    return site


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


EMPTY: dict[str, object] = {}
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


def test_a_matching_node_modules_passes(site: Path) -> None:
    assert check_setup.node_problems(site) == []


def test_a_missing_node_modules_fails(site: Path) -> None:
    shutil.rmtree(site / "node_modules")
    assert check_setup.node_problems(site) == ["site/node_modules is missing."]


def test_an_old_version_fails_and_names_both_versions(site: Path) -> None:
    install(site / "node_modules", "cspell", "10.6.0")
    assert check_setup.node_problems(site) == [
        "site/node_modules has cspell 10.6.0 (bun.lock has 10.7.0)."
    ]


def test_an_old_nested_version_fails(site: Path) -> None:
    install(site / "node_modules", "@commitlint/cli/node_modules/yargs", "17.7.1")
    assert check_setup.node_problems(site) == [
        "site/node_modules has @commitlint/cli/yargs 17.7.1 (bun.lock has 17.7.2)."
    ]


def test_a_missing_direct_dependency_fails(site: Path) -> None:
    shutil.rmtree(site / "node_modules" / "@commitlint")
    assert check_setup.node_problems(site) == ["site/node_modules lacks @commitlint/cli."]


def test_a_missing_bin_link_fails(site: Path) -> None:
    (site / "node_modules" / ".bin" / "cspell").unlink()
    assert check_setup.node_problems(site) == ["site/node_modules/.bin lacks cspell."]


def test_an_uninstalled_package_for_another_platform_is_skipped(site: Path) -> None:
    assert not (site / "node_modules" / "@img").exists()
    assert check_setup.node_problems(site) == []


def test_a_long_list_of_mismatches_is_cut_with_a_count(site: Path) -> None:
    packages: dict[str, list[object]] = {
        f"p{index}": [f"p{index}@2.0.0", "", {}, "sha"] for index in range(8)
    }
    lock: dict[str, object] = {"workspaces": {"": {}}, "packages": packages}
    (site / "bun.lock").write_text(json.dumps(lock), encoding="utf-8")
    for index in range(8):
        install(site / "node_modules", f"p{index}", "1.0.0")
    [problem] = check_setup.node_problems(site)
    assert problem.startswith("site/node_modules has p0 1.0.0 (bun.lock has 2.0.0); ")
    assert "p4 1.0.0" in problem
    assert "p5" not in problem
    assert problem.endswith("; and 3 more.")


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


def test_a_package_json_without_a_version_counts_as_not_installed(site: Path) -> None:
    (site / "node_modules" / "yargs" / "package.json").write_text("[]", encoding="utf-8")
    assert check_setup.node_problems(site) == []
    (site / "node_modules" / "yargs" / "package.json").write_text("{}", encoding="utf-8")
    assert check_setup.node_problems(site) == []


def test_the_repo_site_lock_parses() -> None:
    lock = check_setup.read_bun_lock(REPO_ROOT / "site" / "bun.lock")
    assert "cspell" in check_setup.direct_dependencies(lock)


def interpreter(name: str) -> str:
    path = shutil.which(name)
    assert path is not None, f"{name} is not on PATH: run the tests with `mise run py-test`"
    return path


def uv_env() -> dict[str, str]:
    """The environment without the repo's own .venv, which `uv run` sets."""
    return {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A uv project with no dependencies and a uv.lock, so uv needs no network."""
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\nversion = "0"\nrequires-python = ">=3.9"\n'
        "dependencies = []\n\n[tool.uv]\npackage = false\n",
        encoding="utf-8",
    )
    subprocess.run(["uv", "lock", "--offline", "-q"], cwd=tmp_path, check=True, env=uv_env())
    return tmp_path


def build_venv(project: Path, python: str) -> None:
    subprocess.run(
        [*check_setup.UV_SYNC, "--python", python, "--offline", "-q"],
        cwd=project,
        check=True,
        env=uv_env(),
    )


def test_a_venv_from_the_pinned_python_passes(project: Path) -> None:
    python = interpreter("python3")
    build_venv(project, python)
    assert check_setup.python_problems(project, python) == []


def test_a_venv_from_another_python_fails(project: Path) -> None:
    build_venv(project, interpreter("python3.9"))
    python = interpreter("python3")
    [problem] = check_setup.python_problems(project, python)
    old = check_setup.venv_version(project / ".venv")
    assert old is not None
    assert old.startswith("3.9.")
    pinned = check_setup.python_version(python)
    assert problem == f".venv has Python {old}, and the pinned python3 is {pinned}."


def test_a_missing_venv_fails(project: Path) -> None:
    assert check_setup.python_problems(project, interpreter("python3")) == [".venv is missing."]


def test_a_venv_without_a_version_counts_as_missing(project: Path) -> None:
    (project / ".venv").mkdir()
    (project / ".venv" / "pyvenv.cfg").write_text("home = /x\n", encoding="utf-8")
    assert check_setup.python_problems(project, interpreter("python3")) == [".venv is missing."]


def test_a_lock_that_differs_from_the_project_fails(project: Path) -> None:
    python = interpreter("python3")
    build_venv(project, python)
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            "dependencies = []", 'dependencies = ["no-such-package-824==1.0"]'
        ),
        encoding="utf-8",
    )
    [problem] = check_setup.python_problems(project, python)
    assert problem.startswith(".venv does not match uv.lock. `uv sync --all-groups --locked")
    assert "--check --offline` said:" in problem


def test_an_unrunnable_python_raises(project: Path) -> None:
    build_venv(project, interpreter("python3"))
    with pytest.raises(check_setup.SetupError, match="can't run"):
        check_setup.python_problems(project, str(project / "no-such-python"))


def test_an_unreadable_pyvenv_cfg_raises(project: Path) -> None:
    (project / ".venv" / "pyvenv.cfg").mkdir(parents=True)
    with pytest.raises(check_setup.SetupError, match="can't read"):
        check_setup.python_problems(project, interpreter("python3"))


def test_no_python3_on_path_raises(project: Path) -> None:
    with pytest.raises(check_setup.SetupError, match="no python3 on PATH"):
        check_setup.python_problems(project, None)


def test_a_missing_uv_raises(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build_venv(project, interpreter("python3"))
    monkeypatch.setattr(check_setup, "UV_SYNC", [str(project / "no-such-uv")])
    with pytest.raises(check_setup.SetupError, match="can't run uv"):
        check_setup.python_problems(project, interpreter("python3"))


def test_main_rejects_a_wrong_argument(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_setup.main([], tmp_path) == 2
    assert check_setup.main(["ruby"], tmp_path) == 2
    assert "usage" in capsys.readouterr().err


def test_main_passes_quietly(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_setup.main(["node"], site.parent) == 0
    assert capsys.readouterr().err == ""


def test_main_names_setup_on_failure(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    install(site / "node_modules", "cspell", "10.6.0")
    assert check_setup.main(["node"], site.parent) == 1
    err = capsys.readouterr().err
    assert "cspell 10.6.0" in err
    assert err.endswith("Run 'mise run setup' first.\n")


def test_main_reports_a_bad_lock(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (site / "bun.lock").write_text("[]", encoding="utf-8")
    assert check_setup.main(["node"], site.parent) == 1
    assert "is not a JSON object" in capsys.readouterr().err


def test_main_checks_python(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_setup.main(["python"], project) == 1
    assert "Run 'mise run setup' first." in capsys.readouterr().err


def mise_tasks() -> dict[str, dict[str, object]]:
    config = tomllib.loads((REPO_ROOT / ".mise.toml").read_text(encoding="utf-8"))
    return config["tasks"]


def test_the_require_tasks_run_this_script() -> None:
    tasks = mise_tasks()
    assert tasks["require-setup"]["run"] == "scripts/check_setup.py node"
    assert tasks["require-py-setup"]["run"] == "scripts/check_setup.py python"


def test_py_install_frozen_syncs_like_the_check() -> None:
    expected = " ".join(check_setup.UV_SYNC) + ' --python "$(command -v python3)"'
    assert mise_tasks()["py-install-frozen"]["run"] == expected
