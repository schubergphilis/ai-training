"""Vale matches a rule's literal space across a line break (issues #371, #795).

Vale keeps the line breaks of a wrapped paragraph in the text it matches.
Since Vale 3.28.1 a space between words in a rule pattern also matches a
line break ("Only a space between words matches a line wrap" in its
release notes). Before that, this repository rewrote each such space to
`\\s` after every sync. These tests run the `vale` binary pinned in
.mise.toml on the real rules, as synced and as committed, so a Vale
release without that behavior fails here. The synced packages must be
under .vale/styles/: `mise run setup` fetches them, and CI runs
`prose-sync` before `py-test`.
"""

import pathlib
import shutil
import subprocess

import pytest

import prose_eval
import vale_configs

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
STYLES = REPO_ROOT / ".vale" / "styles"

LITERAL_SPACE_RULE = """\
---
extends: existence
message: "Found '%s'. Say it plainly."
level: error
nonword: true
tokens:
  - "no more than"
"""


# Each case: the rule, and a hit in which one of the rule's literal spaces
# falls on a line break. The first is the paragraph from issue #371.
ISSUE_371 = (
    "Then it asks for the case against it, for the questions left open, and\n"
    "for what each option costs."
)
SPLIT_HITS = {
    "ai-tells.StackedAnaphora": ISSUE_371,
    "ai-tells.MotionMetaphors": "The config then drives\nthe build on every push.",
    "House.VerbTricolon": ISSUE_371,
    "House.Transitions": "The run failed. In\naddition, the log was empty.",
    "House.Idioms": "The second run came at a\nprice for the team.",
}


def _vale(tmp_path: pathlib.Path, rule: str, text: str, rule_text: str = "") -> list[str]:
    """The checks that fire on `text` with only `rule` on, at error.

    A package rule is used as synced, and a House rule as committed, unless
    `rule_text` gives the rule file to use instead.
    """
    style, name = rule.split(".")
    styles = tmp_path / "styles"
    (styles / style).mkdir(parents=True, exist_ok=True)
    source = STYLES / style / f"{name}.yml"
    assert source.is_file(), f"{source} is missing: run 'mise run setup'"
    if rule_text:
        (styles / style / f"{name}.yml").write_text(rule_text)
    else:
        shutil.copy(source, styles / style / f"{name}.yml")
    (tmp_path / ".vale.ini").write_text(
        f"StylesPath = styles\nMinAlertLevel = suggestion\n[*.md]\n{rule} = error\n"
    )
    page = tmp_path / "page.md"
    page.write_text(text + "\n")
    out = subprocess.run(
        ["vale", "--no-exit", "--output=JSON", "--config", str(tmp_path / ".vale.ini"), str(page)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    hits = prose_eval.parse_hits(out)
    return [alert["Check"] for alerts in hits.values() for alert in alerts]


@pytest.mark.parametrize("rule", SPLIT_HITS)
def test_rule_fires_on_a_hit_split_over_two_lines(tmp_path: pathlib.Path, rule: str) -> None:
    assert "\n" in SPLIT_HITS[rule]
    assert rule in _vale(tmp_path, rule, SPLIT_HITS[rule])


@pytest.mark.parametrize("rule", SPLIT_HITS)
def test_rule_fires_on_the_same_hit_on_one_line(tmp_path: pathlib.Path, rule: str) -> None:
    text = SPLIT_HITS[rule]
    assert rule in _vale(tmp_path, rule, text.replace("\n", " "))


# A line break right after punctuation, where the old rewrite turned the
# space after `.` or `,` into `\\s`, and before or after the conjunction
# of a series.
SPLIT_AFTER_PUNCTUATION = [
    # Each case has one possible match, and it spans the break.
    ("ai-tells.StackedAnaphora", "No retries.\nNo backoff."),
    ("ai-tells.StackedAnaphora", "No retries,\nno backoff, no timeout."),
    ("House.VerbTricolon", "It reads files,\nedits them, and runs commands."),
    ("House.VerbTricolon", "It reads files, edits them,\nand runs commands."),
    ("House.VerbTricolon", "It reads files, edits them, and\nruns commands."),
    ("House.VerbTricolon", "It reads files, edits them,\nor runs commands."),
]


@pytest.mark.parametrize(("rule", "text"), SPLIT_AFTER_PUNCTUATION)
def test_rule_fires_on_a_hit_split_right_after_punctuation(
    tmp_path: pathlib.Path, rule: str, text: str
) -> None:
    assert rule in _vale(tmp_path, rule, text)
    assert rule in _vale(tmp_path / "one-line", rule, text.replace("\n", " "))


# A `substitution` rule's swap key with a space in it ("is not" in
# Google.Contractions, at `warning` in .vale.ini).
@pytest.mark.parametrize("text", ["The file is not ready.", "The file is\nnot ready."])
def test_a_multi_word_swap_key_matches_across_a_line_break(
    tmp_path: pathlib.Path, text: str
) -> None:
    assert _vale(tmp_path, "Google.Contractions", text) == ["Google.Contractions"]


# An `exceptions` entry with a space in it ("no longer" in
# ai-tells.ContrastiveNegation). The rule matches the split text, and the
# entry drops the match on one line and split. Without the exceptions the
# split text fires, so the entry is what keeps it quiet.
def _without_exceptions(rule_text: str) -> str:
    head, _, rest = rule_text.partition("exceptions:\n")
    assert rest, "the rule has no exceptions block"
    lines = rest.splitlines(keepends=True)
    while lines and lines[0].startswith(("  ", "\n")):
        lines.pop(0)
    return head + "".join(lines)


@pytest.mark.parametrize("text", ["It passed, no longer broken.", "It passed, no\nlonger broken."])
def test_a_multi_word_exception_applies_across_a_line_break(
    tmp_path: pathlib.Path, text: str
) -> None:
    rule = "ai-tells.ContrastiveNegation"
    source = (STYLES / "ai-tells" / "ContrastiveNegation.yml").read_text(encoding="utf-8")
    assert '  - "no longer"\n' in source
    assert _vale(tmp_path / "with", rule, text) == []
    bare = _without_exceptions(source)
    assert "no longer" not in bare
    assert _vale(tmp_path / "without", rule, text, rule_text=bare) == [rule]


def test_a_literal_space_in_a_rule_matches_a_line_break(tmp_path: pathlib.Path) -> None:
    """The Vale behavior that replaced scripts/vale_linebreaks.py (issue #795).

    A Vale before 3.28.1 kept the line break and missed the split hit, so a
    downgrade fails the second assertion.
    """
    styles = tmp_path / "styles" / "T"
    styles.mkdir(parents=True)
    (styles / "Rule.yml").write_text(LITERAL_SPACE_RULE)
    (tmp_path / ".vale.ini").write_text("StylesPath = styles\n[*.md]\nBasedOnStyles = T\n")
    page = tmp_path / "page.md"

    def fires(text: str) -> bool:
        page.write_text(text)
        result = subprocess.run(
            ["vale", "--output=line", "--config", str(tmp_path / ".vale.ini"), str(page)],
            capture_output=True,
            text=True,
        )
        return "T.Rule" in result.stdout

    assert fires("It says no more than that.\n")
    assert fires("It says no\nmore than that.\n")
    assert fires("It says no more\nthan that.\n")
    # Vale 3.22 dropped a match that ran into the continuation line of a
    # list item or a block quote (docs/prose/README.md).
    assert fires("- It says no\n  more than that.\n")
    assert fires("> It says no\n> more than that.\n")
    assert not fires("It says no more of that.\n")


# Issue #453: the multi-word accept entries and the `TokenIgnores` phrases
# are written with `\s`, so they apply where a line break splits them. Each
# case runs Vale on the committed accept list or the committed ignore, and
# again with the entry's `\s` put back to a space.
ACCEPT = STYLES / "config" / "vocabularies" / "ai-training" / "accept.txt"


def _accept_entries() -> list[str]:
    lines = ACCEPT.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.strip() and not line.startswith("#")]


def _vale_with(
    tmp_path: pathlib.Path,
    rules: list[str],
    text: str,
    *,
    accept: list[str],
    token_ignores: str = "",
) -> list[str]:
    """The checks that fire on `text` with `rules` on, `accept` as the vocabulary.

    Vale.Terms runs in every call, since a vocabulary always feeds it. A
    package rule is used as synced.
    """
    styles = tmp_path / "styles"
    for rule in rules:
        style, name = rule.split(".")
        (styles / style).mkdir(parents=True, exist_ok=True)
        source = STYLES / style / f"{name}.yml"
        assert source.is_file(), f"{source} is missing: run 'mise run setup'"
        shutil.copy(source, styles / style / f"{name}.yml")
    vocab = styles / "config" / "vocabularies" / "T"
    vocab.mkdir(parents=True, exist_ok=True)
    (vocab / "accept.txt").write_text("\n".join(accept) + "\n")
    levels = "".join(f"{rule} = error\n" for rule in rules)
    ignores = f"TokenIgnores = {token_ignores}\n" if token_ignores else ""
    (tmp_path / ".vale.ini").write_text(
        "StylesPath = styles\nMinAlertLevel = suggestion\nVocab = T\n"
        f"[*.md]\nBasedOnStyles = Vale\nVale.Spelling = NO\n{ignores}{levels}"
    )
    page = tmp_path / "page.md"
    page.write_text(text + "\n")
    out = subprocess.run(
        ["vale", "--no-exit", "--output=JSON", "--config", str(tmp_path / ".vale.ini"), str(page)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    hits = prose_eval.parse_hits(out)
    return [alert["Check"] for alerts in hits.values() for alert in alerts]


def _unwidened(entries: list[str], entry: str) -> list[str]:
    assert entry in entries, f"{entry!r} is not in {ACCEPT}"
    return [line.replace(r"\s", " ") if line == entry else line for line in entries]


# Each multi-word accept entry: the rule it exempts, and the exempted text
# split over two lines. The last two exempt Google.Headings, and a heading
# is one line, so for them the split text is miscased: with `\s` Vale.Terms
# reports it wherever the line wraps.
SPLIT_ACCEPT = {
    r"[Ii]t\sis": ("write-good.TooWordy", "The check passed. It\nis ordinary."),
    r"[Ii]t\swas": ("write-good.TooWordy", "The check ran. It\nwas ordinary."),
    r"Learn\sPrompting": ("Vale.Terms", "You learn\nprompting from a guide."),
    r"Execute\sProgram": ("Vale.Terms", "You execute\nprogram steps."),
}


def test_every_multi_word_accept_entry_is_widened_and_has_a_split_case() -> None:
    entries = _accept_entries()
    assert not [entry for entry in entries if " " in entry], "write `\\s` between the words"
    assert sorted(entry for entry in entries if r"\s" in entry) == sorted(SPLIT_ACCEPT)


@pytest.mark.parametrize("entry", SPLIT_ACCEPT)
def test_a_multi_word_accept_entry_applies_across_a_line_break(
    tmp_path: pathlib.Path, entry: str
) -> None:
    rule, text = SPLIT_ACCEPT[entry]
    rules = [] if rule == "Vale.Terms" else [rule]
    entries = _accept_entries()
    widened = _vale_with(tmp_path / "widened", rules, text, accept=entries)
    old = _vale_with(tmp_path / "old", rules, text, accept=_unwidened(entries, entry))
    if rule == "Vale.Terms":
        assert widened == ["Vale.Terms"]
    else:
        assert widened == []
    # Since Vale 3.22.0 a vocabulary phrase with a space matches across a
    # line wrap too ("Vocabularies" in its release notes), so the entry
    # without `\s` gives the same result.
    assert old == widened


# The accepted spelling of each entry, on one line and split. Vale.Terms
# must accept all of them, and Google.Headings must accept the names in a
# heading.
ACCEPTED_TEXT = [
    "The check passed. It is ordinary. it is fine.",
    "The check passed. It\nis ordinary. it\nis fine.",
    "The check ran. It was ordinary. it was fine.",
    "The check ran. It\nwas ordinary. it\nwas fine.",
    "Read Learn Prompting and Execute Program.",
    "Read Learn\nPrompting and Execute\nProgram.",
    "## Notes on Learn Prompting\n\n## Notes on Execute Program",
]


@pytest.mark.parametrize("text", ACCEPTED_TEXT)
def test_vale_terms_accepts_the_widened_entries(tmp_path: pathlib.Path, text: str) -> None:
    rules = ["write-good.TooWordy", "Google.Headings"]
    assert _vale_with(tmp_path, rules, text, accept=_accept_entries()) == []


# Each `TokenIgnores` phrase with a space in it: the config section, the
# pattern, the rule the ignore keeps quiet, and the phrase split over two
# lines. The bibliography YAML is linted with `--ext=.md`, so a Markdown
# page tests its section as well.
SPLIT_IGNORES = {
    "significant harm": (
        "[site/src/content/docs/**/*.{md,mdx}]",
        r'("significant\sharm")',
        "ai-tells.OverusedVocabulary",
        'Practices that cause "significant\nharm" are banned.',
    ),
    "Academy slug": (
        "[*.{yaml,yml}]",
        r"(Academy\s[a-z0-9-]+)",
        "Vale.Terms",
        "See Academy\nintroduction-to-claude-cowork for the course.",
    ),
    "Claude support slug": (
        "[*.{yaml,yml}]",
        r"(Claude\ssupport\s[a-z0-9-]+)",
        "Vale.Terms",
        "See Claude support\nget-started-with-claude-cowork for the page.",
    ),
}


def _token_ignores(config: pathlib.Path, section: str) -> list[str]:
    value = vale_configs.parse_ini(config.read_text(encoding="utf-8"))[section]["TokenIgnores"]
    return [pattern.strip() for pattern in value.split(", ")]


@pytest.mark.parametrize("config", [".vale.ini", ".vale-extended.ini"])
def test_every_token_ignores_phrase_is_widened_and_has_a_split_case(config: str) -> None:
    sections = vale_configs.parse_ini((REPO_ROOT / config).read_text(encoding="utf-8"))
    patterns = {
        (section, pattern)
        for section, keys in sections.items()
        if "TokenIgnores" in keys
        for pattern in _token_ignores(REPO_ROOT / config, section)
    }
    assert not [p for p in patterns if " " in p[1]], "write `\\s` between the words"
    widened = {p for p in patterns if r"\s" in p[1]}
    assert widened == {(section, pattern) for section, pattern, _, _ in SPLIT_IGNORES.values()}


@pytest.mark.parametrize("case", SPLIT_IGNORES)
def test_a_token_ignores_phrase_applies_across_a_line_break(
    tmp_path: pathlib.Path, case: str
) -> None:
    section, pattern, rule, text = SPLIT_IGNORES[case]
    ignores = ", ".join(_token_ignores(REPO_ROOT / ".vale.ini", section))
    rules = [] if rule == "Vale.Terms" else [rule]
    accept = _accept_entries()
    assert _vale_with(tmp_path / "widened", rules, text, accept=accept, token_ignores=ignores) == []
    old = ignores.replace(pattern, pattern.replace(r"\s", " "))
    assert old != ignores
    assert _vale_with(tmp_path / "old", rules, text, accept=accept, token_ignores=old) == [rule]


# The pre-push Vale hooks in prek.toml run the package check from the
# `depends` of `mise run prose` and then Vale (issue #454). They don't run
# `prose-check-configs`.
PACKAGE_CHECK = "scripts/prose_eval.py --check-packages .vale.ini .vale-extended.ini"


def _vale_hook_problem(entry: str) -> str:
    """Why a hook entry would run Vale without the package check first, or ''."""
    vale_at = entry.find(" vale ")
    if vale_at < 0:
        return "does not run vale"
    check_at = entry.find(PACKAGE_CHECK)
    if check_at < 0 or check_at > vale_at:
        return "does not check the packages before vale"
    if f"{PACKAGE_CHECK} && vale " not in entry:
        return "does not join the steps with &&"
    return ""


def _prek_vale_hooks() -> dict[str, str]:
    """The `entry` of each prek.toml hook that runs Vale, by hook id.

    prek.toml writes a hook as an inline table over several lines, which is
    TOML 1.1 and which `tomllib` in Python 3.14 rejects, so the `id` and
    `entry` lines are read directly. Each value is on its own line, and its
    escapes (`\\"`) are also JSON escapes.
    """
    import json

    entries: dict[str, str] = {}
    hook_id = ""
    for line in (REPO_ROOT / "prek.toml").read_text(encoding="utf-8").splitlines():
        key, _, value = line.strip().partition(" = ")
        if key == "id":
            hook_id = json.loads(value.rstrip(","))
        elif key == "entry":
            entries[hook_id] = json.loads(value.rstrip(","))
    return {hook_id: entry for hook_id, entry in entries.items() if " vale " in f" {entry}"}


def test_the_prek_vale_hooks_check_the_packages_before_vale() -> None:
    hooks = _prek_vale_hooks()
    assert sorted(hooks) == ["vale", "vale-yaml"]
    for hook_id, entry in hooks.items():
        assert _vale_hook_problem(entry) == "", hook_id


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ("sh -c 'true && vale \"$@\"' --", "does not check"),
        (f"sh -c 'true && vale \"$@\" && {PACKAGE_CHECK}' --", "does not check"),
        ("sh -c 'cspell \"$@\"' --", "does not run vale"),
        (f"sh -c '{PACKAGE_CHECK} ; vale \"$@\"' --", "does not join"),
        (f"sh -c '{PACKAGE_CHECK} || vale \"$@\"' --", "does not join"),
    ],
)
def test_vale_hook_problem_names_a_hook_that_skips_the_check(entry: str, problem: str) -> None:
    assert _vale_hook_problem(entry).startswith(problem)
