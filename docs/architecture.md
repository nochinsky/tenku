# How Freehand works

A map of the code for whoever changes it next. Read it with the module docstrings: each module opens with a precise
description of what it owns, and this page links them into one picture.

## The idea in one paragraph

The model gets a ~200-word system prompt (`src/freehand/prompt.md`), **one tool (`bash`)**, and a file it may edit:
`transcript.json`, its own context. After every turn the harness appends one status line (turn, context size,
tokens, cost, time). Everything else — planning, reading files, deciding what to forget — is left to the model. The
human side (terminal UI, sessions, undo, export, providers) can be as rich as you like; the model side stays this
small on purpose. The paper ([arXiv 2612.02442](https://arxiv.org/abs/2612.02442)) argues and measures why.

**Design rule:** minimal for the model, complete for the human. Anything that decides for the model (plan mode,
todo tools, sub-agents, automatic compaction, approval prompts) is out of scope by default. Anything the model sees
(`prompt.md`, `tool_specs`, the status line, `[harness]` notes, `session.context_block`) changes benchmark behaviour:
change it deliberately, and measure (see [benchmarks.md](benchmarks.md)).

## Layers

```
cli.py ──────────── argument parsing, subcommands (login, sessions, mcp, doctor, …), headless `-p` (run_print)
  │
  ├─ ui.py ──────── Interactive: the terminal session (slash commands, /undo, /model, …)
  │    │            Renderer: draws what the agent reports (observer); also used by headless runs
  │    ├─ tui.py ── prompt_toolkit input area, pickers (select/confirm/ask/secret), the live bottom of the screen
  │    ├─ meter.py, brand.py, style.py   context bar animation, logo, colour palettes
  │    └─ inputs.py  @file and / completion, images in messages, `!command`
  │
  ├─ session.py ─── sessions on disk, ~/.freehand/config.json, trust, first-message context (AGENTS.md, skills)
  ├─ snapshots.py ─ per-turn git snapshots of the working folder → /undo, /diff
  ├─ export.py ──── history from the journal → resume replay, HTML/Markdown export
  ├─ hooks.py, usercommands.py, mcp.py, connections.py, stats.py
  │
  └─ runtime/ ───── the agent itself (standard library only, Python 3.9+)
       agent.py       Agent: the loop, tool execution, transcript adoption, retries, accounting
       providers.py   Responses / Chat / Anthropic: transcript format + HTTP/SSE per API
       auth.py        ChatGPT sign-in (OAuth) and stored API keys (~/.freehand/auth.json)
       wsclient.py    WebSocket mode of the Responses API (mid-turn steering)
       calltrace.py   lossless record of every request/response, outside the model's reach
       compaction.py  opt-in rolling summaries (off by default)
       progress.py    opt-in progress-update reminders
       shellenv.py    which environment variables bash commands get
       run.sh         entry point when the runtime is copied into a container
```

**Why `runtime/` is stdlib-only:** for benchmarks the runtime directory is copied into task containers that may
only have a system `python3` (see `integrations/harbor.py` and `run.sh`). Keep it importable on Python 3.9 with no
packages (CI's `runtime-python39` job checks this), or drop the rule together with the Harbor adapter.

## A session on disk

`session.create()` makes `~/.freehand/sessions/<id>/` (`$FREEHAND_HOME` moves `~/.freehand`):

```
prompt.md          system prompt, copied from src/freehand/prompt.md (+ INTERACTIVE_NOTE for interactive sessions)
config.json        this session's settings (DEFAULT_CONFIG in runtime/agent.py, overlaid by ~/.freehand/config.json)
session.json       cwd, created, interactive, title
transcript.json    the model's context, in the provider's native format; the model may rewrite it
task.md            headless runs only: the task
log/               journal.jsonl (every event, including what the model later cut), outputs/ (full tool outputs)
.state/            meta.json (counters, cost, hashes), transcript.last_good.json, last_error.txt
images/, snapshots.json   attached images; this session's checkpoints in the folder's snapshot repo
```

Shared state under `~/.freehand/`: `config.json` (settings), `auth.json` (credentials, 0600), `snapshots/` (one
private git repo per working folder), `trace/` (call traces), `trash/` (deleted sessions), `models.json` (catalog
cache).

## One turn (`Agent.run_turn` in runtime/agent.py)

1. `load_transcript_if_edited()` — if the model (or the person, via `/context`) edited `transcript.json`, adopt it.
   If the API later rejects it (HTTP 400), `transcript.last_good.json` is restored and a `[harness]` note says why.
2. `flush_notes()` and queued user messages are appended; optional compaction / progress reminder run.
3. `call_model()` → `provider.send()` (with retries, backoff, HTTP fallback from WebSocket; see `_send_request`,
   `_backoff`, `failure_text`). Error recoveries live right in `run_turn`: unpaired tool calls, rejected images,
   reasoning items from another model.
4. `provider.digest(resp)` → items to append, tool calls, reply text. `account(resp)` updates tokens and cost
   (`PRICING`, `cached_pricing`).
5. No tool calls → the turn ends (`"replied"` interactive, `"done"` headless).
   Otherwise each call runs through `tool_bash()`: `pre_bash_hook`/`post_bash_hook` (set by `hooks.py` from the
   person's hooks), the timeout the model chose, output saved to `log/outputs/` and middle-truncated when long. The
   results are appended, the status line is added, and the loop repeats.

The UI never touches this loop's decisions: `Agent.observe(kind, **data)` reports events (`model_call`,
`tool_start`, `tool_end`, `transcript_edit`, `retry`, …) to `agent.observer`, which is `ui.Renderer`.
Entry points: `Agent.run()` (headless, `task.md`), `Agent.submit(text)` (interactive, one turn per message),
`Agent.interrupted()` (Esc: close open tool calls so the transcript stays valid).

## Providers (runtime/providers.py)

`PROVIDERS = {RESPONSES: Responses, CHAT: Chat, ANTHROPIC: Anthropic}`, looked up with `providers.get(name)`. The
transcript stays in each API's own format, so what the model edits is exactly what is sent. The interface the loop
uses is listed in the module docstring (`user`, `note`, `tool_result`, `digest`, `open_calls`, `pair_calls`,
`strip_images`, `strip_reasoning`, `send`). Anthropic uses the official SDK; the other two are plain HTTP + SSE.
Service presets for `freehand login <service>` (OpenRouter, Gemini, DeepSeek, …) are `SERVICES` in `session.py`;
most are the `Chat` provider with a different `api_base`.

## Interactive session (ui.py)

`ui.Interactive` owns one terminal session: `run()` is the main loop, `handle(text)` routes input (`/command`,
`!shell`, or a message for the model), and `command(text)` dispatches slash commands. The command list and its help
text are `COMMAND_GROUPS`. Turns run on a worker thread so the input stays live; Enter during a turn queues or
steers (`Agent.queue_message`, `steered`).

## Where to change what

| To… | Change | Also |
|---|---|---|
| add a slash command | `COMMAND_GROUPS` + a branch in `Interactive.command` (ui.py) | `docs/usage.md`; `test_terminal.py` checks every command is documented |
| add a `freehand <subcommand>` | `cmd_*` function + `sub.add_parser` in `cli.main` | `docs/usage.md` |
| add a setting | `DEFAULT_CONFIG` and its `"_doc"` entry (runtime/agent.py); `USER_SETTINGS` (session.py) if it may be set globally | `docs/config.md` |
| add a provider / API | a class in `runtime/providers.py` implementing the interface, registered in `PROVIDERS` | fake server in `tests/fake_providers.py`, `test_provider_conformance.py` |
| add a service preset | `SERVICES` in `session.py` | `docs/config.md` |
| change what the model sees | `prompt.md`, `tool_specs`, `status_line`, `session.context_block` | deliberate; re-run benchmarks |
| react to events without touching the model | a hook (`hooks.py`) or an observer event (`Agent.observe`) | `docs/config.md` hooks section |
| change the look | `style.py` (palettes), `ui.Renderer`, `tui.InputArea`, `meter.py` | `test_terminal.py`, `test_tui*.py` |

## Tests

`uv run pytest -q` runs offline in ~2.5 minutes. Model APIs are faked: `tests/fakes.py` (`FakeResponses`, `say`,
`call`, `Stalls`) and `tests/fake_providers.py` script replies; `tests/repl_driver.py` (`Driver`) drives the real
interactive UI in a pseudo-terminal. Every change in behaviour comes with a test; no test calls a real API.
`freehand check` is the live smoke test against a real provider, when you want one.

## Known loose ends

- `/undo` restores every file changed since your last message. `Snapshots.finish()` can record where a turn ended so
  that only files the model touched are restored (`safe_changes`), but only the removed browser UI called it; wiring
  it into `ui.Interactive` after each turn would make terminal undo safer when you edit files during a turn.
- `ui.GATEWAY_DOC` still links to upstream's copy of `docs/gateway.md`.
- The large files (`ui.py`, `runtime/agent.py`, `tui.py`, `runtime/providers.py`) are worth splitting only when a
  feature needs it; their tests make that safe.
