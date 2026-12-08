# How Tenku works

A map of the code for whoever changes it next. Read it with the module docstrings: each module opens with a precise
description of what it owns, and this page links them into one picture.

## The idea in one paragraph

The model gets a ~200-word system prompt (`src/tenku/prompt.md`), **one tool (`bash`)**, and a file it may edit:
`transcript.json`, its own context. After every turn the harness appends one status line (turn, context size,
tokens, cost, time). Everything else — planning, reading files, deciding what to forget — is left to the model. The
human side (terminal UI, sessions, undo, export, providers) can be as rich as you like; the model side stays this
small on purpose. The paper ([arXiv 2612.02442](https://arxiv.org/abs/2612.02442)) argues and measures why.

**Design rule:** minimal for the model, complete for the human. Anything that decides for the model (plan mode,
todo tools, sub-agents, automatic compaction, approval prompts) is out of scope by default. Anything the model sees
(`prompt.md`, `tool_specs`, the status line, `[harness]` notes, `session.context_block`) changes how the model
works: change it deliberately.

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
  ├─ session.py ─── sessions on disk, ~/.tenku/config.json, trust, first-message context (AGENTS.md, skills)
  ├─ snapshots.py ─ per-turn git snapshots of the working folder → /undo, /diff
  ├─ export.py ──── history from the journal → resume replay, HTML/Markdown export
  ├─ hooks.py, usercommands.py, mcp.py, connections.py, stats.py
  │
  └─ runtime/ ───── the agent itself
       agent.py       Agent: the loop, tool execution, transcript adoption, retries, accounting
       providers.py   Responses / Chat / Anthropic: transcript format + HTTP/SSE per API
       auth.py        ChatGPT sign-in (OAuth) and stored API keys (~/.tenku/auth.json)
       net.py         httpx2 clients for every request (HTTP, WebSocket), cancelling a call, network errors
       calltrace.py   lossless record of every request/response, outside the model's reach
       shellenv.py    which environment variables bash commands get
```

**Python 3.14+, dependencies allowed.** Upstream kept `runtime/` stdlib-only and Python 3.9-compatible so it could
be copied into benchmark containers; this fork dropped the benchmark tooling and that rule.

**Networking** goes through one library, httpx2, set up in
`runtime/net.py`: HTTP and server-sent events for the Responses and Chat Completions APIs, the WebSocket mode of the
Responses API, MCP servers over HTTP and the ChatGPT sign-in. `net.SocketTracker` is what lets Esc cut a model call
at once, even before the first byte arrives: httpx2 has no public way to abort a request from another thread, so
`net.hook` registers each new socket and `cancel()` shuts them down. The SSE parser (`providers.iter_sse`) stays
Tenku's own because the ChatGPT route answers without the Content-Type that httpx2's EventSource requires.

**No vendor SDKs.** Every provider is Tenku's own code on that one layer: build the request body from the
transcript, `_post` it, read the stream. The transcript and the call trace are the APIs' raw JSON, sent and kept as
is, so there is nothing for an SDK's typed objects to add. A new provider is the same three parts.

## A session on disk

`session.create()` makes `~/.tenku/sessions/<id>/` (`$TENKU_HOME` moves `~/.tenku`):

```
prompt.md          system prompt, copied from src/tenku/prompt.md (+ INTERACTIVE_NOTE for interactive sessions)
config.json        this session's settings (DEFAULT_CONFIG in runtime/agent.py, overlaid by ~/.tenku/config.json)
session.json       cwd, created, interactive, title
transcript.json    the model's context, in the provider's native format; the model may rewrite it
task.md            headless runs only: the task
log/               journal.jsonl (every event, including what the model later cut), outputs/ (full tool outputs)
.state/            meta.json (counters, cost, hashes), transcript.last_good.json, last_error.txt
images/, snapshots.json   attached images; this session's checkpoints in the folder's snapshot repo
```

Shared state under `~/.tenku/`: `config.json` (settings), `auth.json` (credentials, 0600), `snapshots/` (one
private git repo per working folder), `trace/` (call traces), `trash/` (deleted sessions), `models.json` (catalog
cache).

## One turn (`Agent.run_turn` in runtime/agent.py)

1. `load_transcript_if_edited()` — if the model (or the person, via `/context`) edited `transcript.json`, adopt it.
   If the API later rejects it (HTTP 400), `transcript.last_good.json` is restored and a `[harness]` note says why.
2. `flush_notes()` and queued user messages are appended.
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
`strip_images`, `strip_reasoning`, `send`). All three are plain HTTP + server-sent events through `_post`; Responses
also has the WebSocket mode.
Service presets for `tenku login <service>` (OpenRouter, Gemini, DeepSeek, …) are `SERVICES` in `session.py`;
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
| add a `tenku <subcommand>` | `cmd_*` function + `sub.add_parser` in `cli.main` | `docs/usage.md` |
| add a setting | `DEFAULT_CONFIG` and its `"_doc"` entry (runtime/agent.py); `USER_SETTINGS` (session.py) if it may be set globally | `docs/config.md` |
| add a provider / API | a class in `runtime/providers.py` implementing the interface, registered in `PROVIDERS` | fake server in `tests/fake_providers.py`, `test_provider_conformance.py` |
| add a service preset | `SERVICES` in `session.py` | `docs/config.md` |
| change what the model sees | `prompt.md`, `tool_specs`, `status_line`, `session.context_block` | deliberate |
| react to events without touching the model | a hook (`hooks.py`) or an observer event (`Agent.observe`) | `docs/config.md` hooks section |
| change the look | `style.py` (palettes), `ui.Renderer`, `tui.InputArea`, `meter.py` | `test_terminal.py`, `test_tui*.py` |

## Tests

`uv run pytest -q` runs offline in ~2.5 minutes. Model APIs are faked: `tests/fakes.py` (`FakeResponses`, `say`,
`call`, `Stalls`) and `tests/fake_providers.py` script replies; `tests/repl_driver.py` (`Driver`) drives the real
interactive UI in a pseudo-terminal. Every change in behaviour comes with a test; no test calls a real API.
`tenku check` is the live smoke test against a real provider, when you want one.

## Known loose ends

- `/undo` restores every file changed since your last message. `Snapshots.finish()` can record where a turn ended so
  that only files the model touched are restored (`safe_changes`), but only the removed browser UI called it; wiring
  it into `ui.Interactive` after each turn would make terminal undo safer when you edit files during a turn. The
  owner has their own ideas for undo; discuss before changing it.

## Open decisions (raised in review, not yet decided)

1. **Gateway support** (`docs/gateway.md`, `gateway`/`gateway_route` in `session.py`): one proxy such as LiteLLM
   serving several model families with one key. Remove if no gateway is used.
2. **ChatGPT plan sign-in** (`runtime/auth.py`, OAuth): only needed with a ChatGPT subscription instead of API keys.
3. **WebSocket mode** (`Responses.send_ws` in `runtime/providers.py`): OpenAI only; lets a message steer the model mid-reply.
4. **`tenku check`'s reasoning round trip** (`cli.reasoning_round_trip`): an OpenAI-specific live check.
5. **Default model**: `gpt-6-astra` (`DEFAULT_CONFIG` in `runtime/agent.py`). There is no default effort: it is
   picked per model (`ui.effort_levels`, `session.save_model_effort`), and until then none is sent.
6. **Command output limit**: `tool_output_max_chars` 40,000 per command (middle-truncated, full output saved).
7. **Call trace retention**: every request is kept in full under `~/.tenku/trace/` until its session is deleted;
   consider a retention period or an off switch.
8. **Splitting the large files**: `ui.py` (~3,000 lines) first, e.g. one module per slash command.
