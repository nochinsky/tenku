# How Tenku works

A map of the code for whoever changes it next. Read it with the module docstrings: each module opens with a precise
description of what it owns, and this page links them into one picture.

## The idea in one paragraph

The model gets a ~150-word system prompt (`src/tenku/prompt.md`) and **one tool (`bash`)**. Its context is a file,
`transcript.json`, which the person can edit (`/context`) and the model can add an image to. After every turn the
harness appends one status line (turn, context size, tokens, time). Planning, reading files and how to do the task
are left to the model; what to forget near the context limit is not (below). The human side (terminal UI,
sessions, undo, export, the server connection) can be as rich as you like; the model side stays this small on
purpose. The paper ([arXiv 2612.02442](https://arxiv.org/abs/2612.02442)) argues and measures
why.

The model runs on a server the person starts (llama.cpp, vLLM, Ollama, LM Studio) and Tenku reaches it through the
one API they all serve, OpenAI-compatible Chat Completions. There is no account, sign-in, cloud API or price table.

**Design rule:** minimal for the model, complete for the human. Anything that decides for the model (plan mode,
todo tools, sub-agents, approval prompts) is out of scope by default. The one exception is the context limit
(`Agent.manage_context`): at 80% of the window the output of all but the last 10 commands becomes a line naming the
file that holds it, then, if that leaves more than 60%, reasoning from before the person's latest message goes.
It never summarizes: masking old output matched summaries at half the cost (arXiv 2508.21433), and models of this
size do not manage their own context (arXiv 2610.34425). Anything the model sees
(`prompt.md`, `tool_specs`, the status line, `[harness]` notes, `session.context_block`) changes how the model
works: change it deliberately.

## Layers

```
cli.py ──────────── argument parsing, subcommands (connect, sessions, mcp, doctor, …), headless `-p` (run_print)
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
  ├─ kvcache.py ─── a llama.cpp server's cache of a session, saved when it ends and restored when it is resumed
  ├─ hooks.py, usercommands.py, mcp.py, connections.py, stats.py
  │
  └─ runtime/ ───── the agent itself
       agent.py       Agent: the loop, tool execution, transcript adoption, retries, accounting
       providers.py   Chat Completions: transcript format, request body, HTTP/SSE, model quirks
       auth.py        the server's saved key (~/.tenku/auth.json) and small JSON requests
       net.py         httpx2 clients for every request, cancelling a call, network errors
       calltrace.py   lossless record of every request/response, outside the model's reach
       shellenv.py    which environment variables bash commands get
```

**Python 3.14+, dependencies allowed.** Upstream kept `runtime/` stdlib-only and Python 3.9-compatible so it could
be copied into benchmark containers; this fork dropped the benchmark tooling and that rule.

**Networking** goes through one library, httpx2, set up in `runtime/net.py`: HTTP and server-sent events for Chat
Completions, the server's model list and llama.cpp's `/props` and `/slots`, and MCP servers over HTTP.
`net.SocketTracker` is what lets Esc cut a model call at once, even before the first byte arrives: httpx2 has no
public way to abort a request from another thread, so `net.hook` registers each new socket and `cancel()` shuts
them down. The SSE parser (`providers.iter_sse`) stays Tenku's own because some servers answer without the
Content-Type that httpx2's EventSource requires.

**No SDK.** The API is Tenku's own code on that one layer: build the request body from the transcript, `_post` it,
read the stream. The transcript and the call trace are the API's raw JSON, sent and kept as is, so there is nothing
for an SDK's typed objects to add.

## A session on disk

`session.create()` makes `~/.tenku/sessions/<id>/` (`$TENKU_HOME` moves `~/.tenku`):

```
prompt.md          system prompt, copied from src/tenku/prompt.md (+ INTERACTIVE_NOTE for interactive sessions)
config.json        this session's settings (DEFAULT_CONFIG in runtime/agent.py, overlaid by ~/.tenku/config.json)
session.json       cwd, created, interactive, title
transcript.json    the model's context: Chat Completions messages without the system one; the model may rewrite it
task.md            headless runs only: the task
log/               journal.jsonl (every event, including what the model later cut), outputs/ (full tool outputs)
.state/            meta.json (counters, tokens, hashes), transcript.last_good.json, last_error.txt
images/, snapshots.json   attached images; this session's checkpoints in the folder's snapshot repo
```

Shared state under `~/.tenku/`: `config.json` (settings, saved server connections), `auth.json` (the server's key,
0600), `snapshots/` (one private git repo per working folder), `trace/` (call traces), `trash/` (deleted sessions),
`models.json` (the servers' model lists), `server-caches.json` (which session's llama.cpp cache is in which file on
the server).

## One turn (`Agent.run_turn` in runtime/agent.py)

1. `load_transcript_if_edited()` — if the model (or the person, via `/context`) edited `transcript.json`, adopt it.
   If the API later rejects it (HTTP 400, 422 or 500), `transcript.last_good.json` is restored and a `[harness]` note
   says why.
2. `flush_notes()` and queued user messages are appended.
3. `call_model()` → `provider.send()` (with retries and backoff; see `_send_request`,
   `_backoff`, `failure_text`). Error recoveries live right in `run_turn`: unpaired tool calls, rejected images,
   reasoning a server will not take back, tool calls with broken arguments.
4. `provider.digest(resp)` → items to append, tool calls, reply text. `account(resp)` adds up the tokens and the
   server's timings.
5. No tool calls → the turn ends (`"replied"` interactive, `"done"` headless).
   Otherwise each call runs through `tool_bash()`: `pre_bash_hook`/`post_bash_hook` (set by `hooks.py` from the
   person's hooks), the timeout the model chose, output saved to `log/outputs/` and middle-truncated when long. The
   results are appended, the status line is added, and the loop repeats.

The UI never touches this loop's decisions: `Agent.observe(kind, **data)` reports events (`model_call`,
`tool_start`, `tool_end`, `transcript_edit`, `retry`, …) to `agent.observer`, which is `ui.Renderer`.
Entry points: `Agent.run()` (headless, `task.md`), `Agent.submit(text)` (interactive, one turn per message),
`Agent.interrupted()` (Esc: close open tool calls so the transcript stays valid).

## The API (runtime/providers.py)

`providers.Chat` is the one API, returned by `providers.get()`; a session made by an older Tenku for the Responses
or Anthropic API is refused there with a message. The transcript stays in the API's own format, so what the model
edits is exactly what is sent. The interface the loop uses is listed in the module docstring (`user`, `note`,
`tool_result`, `digest`, `open_calls`, `pair_calls`, `strip_images`, `strip_reasoning`, `send`). What differs by
model is decided from its name and what the server says: which models get `reasoning_content` back
(`_chat_sends_reasoning`), which take `reasoning_effort` (`_chat_effort`, or the levels llama.cpp lists in
`/props`), Mistral's 9-character tool call IDs.

`tenku connect` and `/connect` (`cli.connect_server`, `ui.Interactive.connect`) set up the server: its address, a
key saved in auth.json, and a model from its list (`session.refresh_models`, with llama.cpp's launch context and
`/props` read in `session.py`). `connections.py` keeps each server's settings as a profile in config.json.

## Interactive session (ui.py)

`ui.Interactive` owns one terminal session: `run()` is the main loop, `handle(text)` routes input (`/command`,
`!shell`, or a message for the model), and `command(text)` dispatches slash commands. The command list and its help
text are `COMMAND_GROUPS`. Turns run on a worker thread so the input stays live; Enter during a turn queues a
message that the model gets with its next request (`Agent.queue_message`).

## Where to change what

| To… | Change | Also |
|---|---|---|
| add a slash command | `COMMAND_GROUPS` + a branch in `Interactive.command` (ui.py) | `docs/usage.md`; `test_terminal.py` checks every command is documented |
| add a `tenku <subcommand>` | `cmd_*` function + `sub.add_parser` in `cli.main` | `docs/usage.md` |
| add a setting | `DEFAULT_CONFIG` and its `"_doc"` entry (runtime/agent.py); `USER_SETTINGS` (session.py) if it may be set globally | `docs/config.md` |
| handle a model's or server's quirk | `providers.Chat.body` / `read_stream` (runtime/providers.py) | `tests/fake_providers.py`, `test_provider_conformance.py` |
| change what the model sees | `prompt.md`, `tool_specs`, `status_line`, `session.context_block` | deliberate |
| react to events without touching the model | a hook (`hooks.py`) or an observer event (`Agent.observe`) | `docs/config.md` hooks section |
| change the look | `style.py` (palettes), `ui.Renderer`, `tui.InputArea`, `meter.py` | `test_terminal.py`, `test_tui*.py` |

## Tests

`uv run pytest -q` runs offline in ~2.5 minutes. Model servers are faked: `tests/fakes.py` (`FakeModel`, `say`,
`call`, `Stalls`) and `tests/fake_providers.py` (`FakeChat`) script replies, and `test_llamacpp.py` fakes a llama.cpp
server's own endpoints; `tests/repl_driver.py` (`Driver`) drives the real interactive UI in a pseudo-terminal. Every
change in behaviour comes with a test; no test calls a real server. `tenku check` is the live smoke test against
your own server, when you want one.

## Known loose ends

- `/undo` restores every file changed since your last message. `Snapshots.finish()` can record where a turn ended so
  that only files the model touched are restored (`safe_changes`), but only the removed browser UI called it; wiring
  it into `ui.Interactive` after each turn would make terminal undo safer when you edit files during a turn. The
  owner has their own ideas for undo; discuss before changing it.

## Open decisions (raised in review, not yet decided)

1. **No default model or server**: `tenku connect` sets both, the model picked from the server's list. With no model
   named the request carries none, which a llama.cpp server of one model answers with that model and most other
   servers refuse. There is no default effort: it is picked per model
   (`ui.effort_levels`, `session.save_model_effort`), and until then none is sent.
2. **Command output limit**: `tool_output_max_chars` 40,000 per command (middle-truncated, full output saved).
3. **Call trace retention**: every request is kept in full under `~/.tenku/trace/` until its session is deleted;
   consider a retention period or an off switch.
4. **Splitting the large files**: `ui.py` (~3,000 lines) first, e.g. one module per slash command.
