# Supply chain

How this repository pins what it installs and how it keeps the pins free
of known advisories. `AGENTS.md` "Supply chain" states each rule in one
line and points here. `docs/agents/mise-refresh.md` is the procedure for
moving the mise pin in CI.

## Network checks

`mise run links` (lychee, external URLs) and `mise run site-audit`
(`bun audit`) are network calls that flake, so they're not part of `ci`.
Run them now and then. `mise run vuln` (osv-scanner over `uv.lock` and
`site/bun.lock`) is a network call too and stays out of `ci`, but the CI
workflow runs it in its own `vuln` job, so a known advisory against a
pinned version fails the pull request. `.github/workflows/vuln.yml` runs
the same scan on `main` every Monday, so an advisory published while
nobody pushes fails a scheduled run. An advisory without a fix gets an
expiring entry in `osv-scanner.toml` (below), which the maintainer
approves.

## Rules and procedures

- `site/bun.lock` is committed and must stay in the tree. `mise run ci` and CI
  install with `site-install-frozen`. Use `mise run site-install` when
  deliberately changing dependencies, and commit the result.
- In `site/package.json` every dependency is an exact version, tools and
  libraries alike, and `bun.lock` pins the whole tree. An upgrade is a
  deliberate choice: a dependabot pull request or `mise run site-install`
  after editing the version, and never a range. The prek hooks and
  `mise run spell` run `markdownlint-cli2`, `@commitlint/*` and `cspell`
  from `site/node_modules/.bin`, so `site-install-frozen` (part of
  `mise run setup`) comes before `lint` and `spell`. `require-setup`, a
  `depends` of those tasks, runs `scripts/check_setup.py node`: it compares
  the version in each installed `package.json` with `site/bun.lock`,
  checks that every package the site needs is installed, without network,
  and names `mise run setup` when a pull brought a lock bump that the
  install doesn't have yet (#824). It reads bun's hoisted layout, which
  `site/bunfig.toml` pins over a global `~/.bunfig.toml`, and names
  `mise run site-install` when `bun.lock` itself lacks an entry. The
  script runs on the pinned Python, so `deploy.yml` installs `python`
  along with `bun`. `@playwright/test` is the one
  Playwright package (the screenshot script imports `chromium` from it
  too).
- `site/package.json` sets `"trustedDependencies": []`, so bun runs no
  install script of any dependency. An explicit list replaces bun's
  default trusted list (<https://bun.com/docs/install/lifecycle>), and
  `bun pm default-trusted` prints that default. The build needs no
  script today: bun links the `esbuild` binary from its platform package
  in place of its `postinstall`, and skips the scripts of `sharp` 0.33 and
  later, which loads its prebuilt `@img/*` package
  (<https://github.com/oven-sh/bun/blob/main/src/install/postinstall_optimizer.rs>).
  The installed `sharp` 0.35 has no install script at all, so only the
  `postinstall` of `esbuild` is affected today.
  To trust a package, run `bun pm untrusted` in `site/` after
  the install, add the name to the array in the same pull request as the
  dependency, and say in the pull request which script runs and why the
  build needs it.
- `uv.lock` is committed and must stay in the tree. `mise run ci` and CI
  install with `py-install-frozen`. The dev group in `pyproject.toml` is
  exact-pinned. Use `mise run py-install` when deliberately changing it,
  and commit the result. The group also holds the Python tools that the
  `prek.toml` hooks run from `.venv` (see the `prek.toml` bullet below).
  `py-install-frozen` and `py-install` pass `--python` with the path of
  the pinned `python3`, so they replace a `.venv` built with an older pin.
  `uv sync` without it keeps any `.venv` that satisfies `requires-python`.
  `require-py-setup`, a `depends` of `lint`, runs
  `scripts/check_setup.py python`. It compares the Python version of
  `.venv` with the pinned `python3` and runs the `uv sync` of
  `py-install-frozen` with `--check --offline`, and names
  `mise run setup` when either differs (#824). It names
  `mise run py-install` when `uv.lock` itself differs from
  `pyproject.toml`.
- `mise run site-audit` (`bun audit`) must be clean. Fix an advisory in a
  *transitive* package with the `overrides` block in `site/package.json`.
- `mise run vuln` (osv-scanner) must be clean. The task scans `uv.lock`
  and `site/bun.lock` by name and fails when either is missing or does
  not parse. A new lockfile goes in the list of the task in `.mise.toml`.
  CI runs the task as the `vuln` job on every push and pull request.
  `.github/workflows/vuln.yml` also runs it on `main` every Monday (cron
  `17 6 * * 1`, and on `workflow_dispatch`). The weekly run is needed
  because GitHub's dependency graph reads `package.json` and not
  `site/bun.lock`, so dependabot alerts see only a small part of the npm
  tree. GitHub emails the last person who changed the cron line when a
  scheduled run fails, and there is no other notifier. In a public
  repository GitHub also disables a scheduled workflow after 60 days
  without repository activity. A Monday with no run under Actions is the
  cue to re-enable it there, and a quiet quarter isn't a sign that the
  scan is passing. Every advisory the scanner
  reports counts. An advisory without a fix keeps the scan red until a
  fix ships, the dependency is replaced, or it gets an override.
  The override is an `[[IgnoredVulns]]` entry in the root
  `osv-scanner.toml`, which the task passes with `--config`. Each entry
  names one advisory, has an `ignoreUntil` date at most 30 days ahead,
  and has a `reason` that starts with the issue tracking the fix (`#702: ...`). `tests/test_osv_ignores.py` checks the format. When the date
  passes, the scan fails again. An agent may add, extend or remove an
  entry, after it checks that no fixed version exists and files the
  issue. Each edit to the file asks the maintainer first: an `ask` rule
  for `Edit` and `Write` in `.claude/settings.json`, and the Bash guard
  answers `ask` for a shell write to it. Remove an entry once its fix
  ships. Fix a Python advisory by editing the `==` pin in
  the `dev` group of `pyproject.toml` and running `mise run py-install`.
  For a transitive package, add a
  `[tool.uv] constraint-dependencies` entry in `pyproject.toml` and run
  `mise run py-install` again.
- Pin GitHub Actions to full-length commit SHAs. `zizmor` enforces it.
- Every `.mise.toml` tool is exact-pinned and invisible to dependabot.
  Refresh with `mise up` and read the diff.
- Every platform entry in `mise.lock` has a `checksum`, and
  `tests/test_mise_lock.py` fails on one without it. zizmor publishes no
  musl Linux binary, so `mise lock` writes its `linux-arm64-musl`,
  `linux-x64-musl` and `linux-x64-musl-baseline` entries either with only
  `provenance` or, since mise 2026.10.8, with the URL and checksum of the
  glibc binary, which doesn't run on musl. The repository sets no `lockfile_platforms`, so without
  `--platform` `mise lock` locks the platforms already in the lockfile
  ([`mise lock`](https://mise.jdx.dev/cli/lock.html)), and the
  other tools keep those three, so a bare `mise lock` writes the three
  zizmor entries back. Delete them after every `mise lock` run.
- CI pins the mise version and its checksum on every `mise-action` step.
  `docs/agents/mise-refresh.md` is the procedure for moving that pin, and
  `mise run mise-refresh <version>` does its download, verify and hash steps.
- prek installs nothing. Every `prek.toml` hook is a `builtin` hook,
  which is Rust code inside the prek binary pinned in `.mise.toml`, or a
  `local` `system` hook that runs a tool from `.venv` (`uv.lock`),
  `site/node_modules` (`site/bun.lock`) or `.mise.toml`. A remote hook
  repo makes prek download and build packages when it prepares the hook.
  For the Python hook repos that meant an unpinned `setuptools` from the
  hook's build requirements and pins without hashes (#823).
  `tests/test_prek_hooks.py` fails on a remote repo, a local hook with
  another language than `system`, or `additional_dependencies`. To add a
  hook, add its tool to one of those lock files first. To bump one, bump
  the tool there.
