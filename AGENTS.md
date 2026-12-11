# Rules for coding agents in this repository

Tenku itself loads this file into the first message of a session started here. Other agents that read `AGENTS.md`
do the same. This repository is Tenku, a personal, terminal-only fork of microsoft/FreeHand for local models
([docs/upstream.md](docs/upstream.md)): it talks to one OpenAI-compatible Chat Completions server the person runs
(llama.cpp, vLLM, Ollama, LM Studio), with no sign-in, cloud API or costs.
How the code fits together, and where to change what, is in [docs/architecture.md](docs/architecture.md): read it first.

## Commands

```bash
uv sync --extra dev            # set up
uv run pyflakes src tests      # lint; must print nothing
uv run pytest -q               # all tests, offline, about 2.5 minutes
uv run pytest -q tests/test_runtime.py -k <name>   # one test
```

CI (`.github/workflows/ci.yml`) runs the lint, the tests and a build on Linux and macOS for every push to `main` and
every pull request. `gh workflow run ci.yml` starts it by hand; `gh run list` shows the results.

## Layout

- Python 3.14+ everywhere. Dependencies are fine where they make the code simpler; add them to `pyproject.toml`.
- `src/tenku/runtime/`: the agent loop, the Chat Completions API, the server's saved key and the call trace.
- `src/tenku/`: the command line and the interactive interface (prompt_toolkit, rich).
- There is no browser or desktop interface: they were removed in this fork. Anything for people is in the terminal.
- `src/tenku/mcp.py`: the MCP client behind `tenku mcp`. Servers are reached from bash; they are never turned
  into tools of the model.
- `src/tenku/prompt.md`: the system prompt.
- `tests/`: offline tests. `fakes.py` and `fake_providers.py` script a model server; `repl_driver.py` drives the
  interactive interface in a pseudo-terminal.

## Rules

The design rule is **minimal for the model, complete for the human**: changes that serve the person at the keyboard
(display, sessions, undo, export, the server connection) are welcome; changes that decide for the model are not.

- What the model sees (`prompt.md`, the tool descriptions in `tool_specs`, the status line, harness notes, the
  first message's context block in `session.context_block`) is not changed as part of another task. Ask first.
- Do not add a feature that decides something for the model: no plan mode, todo tool, sub-agent tool or approval
  prompt. The one exception is the context limit: near it, the harness hides old command output (kept whole in
  files) and then reasoning from before the person's latest message. It never summarizes or rewrites anything.
- A change in behaviour comes with a test. Never call a real model API from a test.
- The version lives in two places that must match: `__version__` in `src/tenku/__init__.py` and `VERSION` in
  `src/tenku/runtime/agent.py`. Releases are cut as in [docs/releasing.md](docs/releasing.md).
- Add a line under "Unreleased" in `CHANGELOG.md` for anything a user would notice.
- Lines are at most 120 characters. Comments say why, not what.
- Never write credentials, tokens or the contents of `~/.tenku/auth.json` to a log, transcript or test fixture.
- After implementing a feature and verifying that its tests pass, commit your changes for that feature.
- Commit only your own changes; leave unrelated or pre-existing changes untouched unless explicitly asked to
  include them.
- Do not push or tag unless asked.
