# AGENTS.md

## Mission

CLU implements the messaging protocol used by SDSS actors, and provides the base classes to write actors and clients. New-style actors exchange JSON messages through AMQP (RabbitMQ). Legacy-style actors communicate over TCP sockets with `tron`, using SDSS-style keywords. CLU also includes a `click`-based command parser, keyword models validated with JSON schemas, a command line client (`clu`), a websocket server, and tools for testing actors.

CLU is an `asyncio` library, published on PyPI as `sdss-clu` and imported as `clu`. Many actors at both observatories (for example `jaeger`) depend on it, so a change in behaviour here propagates to code that controls real hardware.

Keep changes small, correct, and consistent with the existing architecture. Prefer the least invasive fix that preserves the public API and the message protocol.

## Project structure

- `python/clu/base.py` — `BaseClient`, `BaseActor`, and `Reply`. The common `write()` logic for all the actors lives here.
- `python/clu/client.py` — `AMQPClient` and `AMQPReply`: sending commands, handling replies, and monitoring the connection.
- `python/clu/actor.py` — `AMQPActor`, `JSONActor` (JSON over TCP), and their base classes.
- `python/clu/command.py` — `Command`, `TimedCommand`, and command status and reply handling.
- `python/clu/parsers/` — Command parsers. `click.py` is the default one and includes the built-in commands (`ping`, `version`, `help`, etc.); `json.py` is an alternative parser for JSON commands.
- `python/clu/model.py` — Keyword models and schema validation (`Model`, `ModelSet`).
- `python/clu/protocol.py` — Low-level transport: TCP servers and clients, and the AMQP `TopicListener`, including reconnection.
- `python/clu/legacy/` — `LegacyActor` and the connection to `tron`. `legacy/types/` is code adapted from `opscore`, including a copy of PLY.
- `python/clu/device.py`, `python/clu/store.py`, `python/clu/websocket.py` — TCP device helper, keyword store, and websocket server (requires the `websockets` extra).
- `python/clu/testing.py` — Public helpers for testing actors (`setup_test_actor`, mock replies). Used by the test suites of other packages.
- `python/clu/tools.py` — Command status flags, mixins, logging handler, and other utilities.
- `python/clu/__main__.py` — The `clu` command line interface.
- `scripts/` — Standalone scripts that are not part of the package. `clu-stream-keeper.py` archives the replies of the actors in a RabbitMQ stream, runs as a systemd service, and can only use the standard library.
- `tests/` — `pytest` tests. `tests/conftest.py` has the actor and client fixtures, and `tests/rabbitmq.py` starts a temporary RabbitMQ server.
- `docs/sphinx/` — Sphinx documentation, with example actors in `docs/sphinx/examples/`.
- `pyproject.toml` — Package configuration, dependencies, and `ruff`, `ty`, and `pytest` settings. Dependencies are managed with `uv` (`uv.lock`).

## Working rules

- Preserve backwards compatibility of the public API, including `clu.testing` and the methods that actors commonly override, unless a task explicitly requires a breaking change.
- Treat the message format as a public interface: AMQP headers, routing keys, queue names, message codes, the JSON message structure, and the legacy reply format. Actors running different versions of CLU talk to each other, so prefer adding optional fields over changing or removing existing ones.
- When changing behaviour shared by several actor types, check the AMQP, JSON, and legacy implementations. `write()` is common, but each class has its own `_write_internal()`, and `BaseLegacyActor` also overrides `write()`.
- Keep the code compatible with all the supported Python versions (3.10 to 3.14). The `ruff` target is `py310`, so `ruff` flags newer syntax, but not standard library features that are missing in older versions.
- Do not block the event loop. Run blocking or CPU-heavy work in an executor. Make sure that background tasks are cancelled when the client or actor stops.
- Do not modify `python/clu/legacy/types/` unless the change specifically targets it. It is excluded from `ruff`, `ty`, and coverage.
- In code that handles a command, report to the user through the command (`command.info()`, `command.fail()`, etc.). Use the client or actor logger (`self.log`) for internal messages.
- Avoid unrelated refactors or broad cleanup in the same patch.
- Match the surrounding style and naming conventions of the file being edited. New Python files start with the same header block as the existing ones.
- Update the Sphinx documentation when a change affects usage. Keep `README.md` for installation instructions and high-level descriptions.

### Tests

- Add or update tests for any bug fix or feature change that affects runtime behaviour.
- Aim for full test coverage of new and changed code. This is not a blocking requirement, but the overall coverage should not decrease.
- Use the fixtures in `tests/conftest.py` and the helpers in `clu.testing`. Never connect to a real `tron` or to a production RabbitMQ server.
- Keep tests independent and fast. Mock long waits and timeouts unless that is what the test is about.
- `asyncio_mode` is `auto`, so asynchronous tests do not need a decorator.
- Do not commit coverage output (`.coverage`, `coverage.xml`, `htmlcov/`) or cache directories.

### Git and GitHub workflow

- Do not commit or push anything without explicit permission.
- Unless explicitly asked, commit the changes directly to `main`, but do not commit and push in one action, since the user may want to open a PR with the just committed changes.
- Try to follow the 72/80 rule for commit messages: aim for 72 characters or fewer in the subject, and no more than 80 if necessary for clarity.
- Keep PR titles reasonably short (ideally no more than 60 characters).
- Use the `gh` CLI for all GitHub interactions.
- When asked to work on a GitHub issue, assign it to the user and create a branch prefixed with the type and issue number (e.g., `fix/42-short-description` or `feat/42-short-description`).
- Reference the issue number in commit messages, and include `Closes #42` (or `Fixes #42`) in the PR description so that GitHub closes the issue on merge.

### Maintaining the CHANGELOG.md file

- The second level header is the release version, in the format `## <version> - <release-date>` (for example `## 2.6.1 - February 6, 2026`). Changes to the currently untagged version go under `## Next release`.
- Possible subsections, in this order, are:
  - `### 🔥 Breaking changes` for breaking changes.
  - `### 🚀 New` for new features.
  - `### ✨ Improved` for improvements on existing features.
  - `### 🔧 Fixed` for bug fixes.
  - `### ⚙️ Engineering` for behind-the-scenes changes that do not affect the user (packaging, linting, build system, etc.)
- Use `*` for list items. Changes that come from a PR start with a full link to it: `* [#<PR-number>](https://github.com/sdss/clu/pull/<PR-number>): <text describing the change>`. If a change comes from several PRs, link all of them, separated by commas.
- If a PR has multiple changes in the same subsection, list the PR once, followed by a nested list with one sub-item per change.
- Keep items with PR numbers on top and ordered by PR.
- Keep entries to a sentence or a short paragraph with the main user-visible changes.
- Do not hard-wrap lines in Markdown files, and keep them properly formatted and linted.

### Tagging

- Only tag when asked. If the request does not include a version or the semantic part to update (for example `Tag a new minor version`), confirm it with the user first.
- Tag names are NOT prefixed by a `v`. Update the version in `pyproject.toml` and `uv.lock` (with `uv lock`), convert the `Next release` section in `CHANGELOG.md` to the released format, and commit as `Release <version>`.
- Pushing a tag triggers the release workflow, which creates the GitHub release from `CHANGELOG.md` and publishes the package to PyPI.
- After tagging and pushing, bump the version to the next alpha release using PEP 440 format (e.g., from `2.6.1` to `2.6.2a1`), also in `uv.lock`, with a commit message `Bump version to <version>`. Do not add the `Next release` header until the first change.

## Validation commands

Set up the environment with `uv sync --all-groups --all-extras`. Run the smallest relevant validation for the scope of the change first, then the full checks:

- `uv run pytest --no-cov tests/test_command.py` (focused tests)
- `uv run pytest`
- `uv run ruff check python/ tests/`
- `uv run ruff format --check python/ tests/`
- `uv run ty check`
- `uv run sphinx-build -b html docs/sphinx docs/sphinx/_build/html` for documentation changes

The AMQP and websocket tests need RabbitMQ installed, but not running: the fixtures start their own server on a free port. By default they use the Homebrew installation in `/opt/homebrew/opt/rabbitmq/sbin/`. For other locations, set `PYTEST_RABBITMQ_SERVER` and `PYTEST_RABBITMQ_CTL` to the paths of `rabbitmq-server` and `rabbitmqctl`.

`ty` is not part of the CI, but it must pass without errors or warnings. `python/clu/legacy/types/` and `docs/sphinx/examples/` are excluded from the check. If a diagnostic cannot reasonably be fixed, silence it on that line with `# ty: ignore[<rule>]` and a short comment explaining why.

## Before finishing

- Verify the relevant checks pass before claiming completion.
- Summarise the verification commands and outcomes in the final response, including any tests that could not run (for example, because RabbitMQ is not available).
- Keep commit messages and PR summaries focused on the behaviour that changed.

## Communication expectations

- Be explicit about assumptions when something is ambiguous.
- Call out risk or edge cases when a fix changes observable behaviour, especially anything that affects the message protocol or existing actors.
- If a task is blocked by missing context, ask for the required information instead of guessing.
