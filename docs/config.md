# Configuration

Freehand keeps everything under `~/.freehand/` (or `$FREEHAND_HOME`).

| Path | Contents |
|---|---|
| `config.json` | your settings: the defaults of new sessions, and how the interface looks |
| `auth.json` | credentials (mode 0600): the ChatGPT sign-in and API keys saved with `freehand login` |
| `AGENTS.md` | your own instructions, given to the model at the start of every session |
| `skills/` | your skills (see [Skills](usage.md#skills)) |
| `sessions/` | one directory per session |
| `workspaces/` | persistent working directories for No project sessions; kept when conversations are deleted |
| `models.json` | cached model list and context windows |
| `history` | what you typed, for the up arrow |

## `config.json`

One JSON object. Every key is optional. Slash commands write some of them (`/model`, `/effort`, `/theme`,
`/thinking`), and so does the question about trusting a folder.

A file that is not valid JSON stops Freehand at startup with the line and column of the mistake. It is never
replaced by defaults and never written over.

### Model and provider

| Key | Values | Default | Meaning |
|---|---|---|---|
| `provider` | `openai-responses`, `anthropic`, `openai-chat` | `openai-responses` | the API of new sessions; `--provider` overrides it for one |
| `model` | a model name | `gpt-6.1-sol`, or `claude-opus-5-5` with `anthropic` | written by `/model`; `--model` overrides it |
| `reasoning_effort` | `low`, `medium`, `high`, `xhigh`, `max` | `high` | written by `/effort`; `--effort` overrides it |
| `api_base` | a URL | the provider's own | where requests go; the OpenAI ones include `/v1` |
| `api_key_env` | a variable name | `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` | which key signs requests (see below) |
| `auth` | `auto`, `chatgpt`, `api_key`, `none` | `auto` | `auto` uses the ChatGPT sign-in when there is one, else the key |
| `request_extra` | an object | none | `openai-chat` only: extra fields for every request |
| `mid_turn_steering` | `auto`, `true`, `false` | `auto` | send a message typed while the model works into its running response (Responses WebSocket mode); `auto`: the GPT-6 family at `api.openai.com`, in interactive sessions (see [usage](usage.md#steering-a-running-response)) |
| `bash_timeout_s` | seconds | `120` | how long a command runs when the model does not say |
| `request_max_retries` | 0–100 | `4` | retries for HTTP 5xx and failed request connections |
| `stream_max_retries` | 0–100 | `5` | retries for interrupted responses, per transport |
| `unbounded_connection_retries` | boolean | `true` | keep waiting for a lost remote network until stopped |
| `stream_idle_timeout_ms` | milliseconds | `300000` | timeout waiting for response data |
| `retry_budget_s` | seconds or `null` | `null` | optional cap on accumulated retry waits, excluding request time |
| `gateway` | an object | none | one service for several model families: see [gateway.md](gateway.md) |
| `mcp_servers` | `{"<name>": {...}}` | none | MCP servers, written by `freehand mcp add`: see [MCP servers](usage.md#mcp-servers) |

`model`, `api_base`, `api_key_env`, `auth` and `request_extra` belong to the `provider` in the same file; a session
started with another `--provider` does not take them.

### Retries and recovery

Requests use exponential backoff starting at 200 ms with ±10% jitter. Server `Retry-After` seconds or HTTP dates
are respected without shortening a long delay. After HTTP retries, only server advice permits another batch of
5xx requests. Typed rate limits and interrupted streams use the stream retry count; quota, authentication and
invalid-request errors stop. An expired ChatGPT access token is refreshed once.

When a remote connection cannot be established, the default is to keep the turn alive: after request retries,
wait 5, 10, 20, 40, then 60 seconds between new batches. Stop interrupts the wait immediately. Set
`unbounded_connection_retries` to `false` for bounded unattended runs. A refused local endpoint stops after
three attempts so the missing server can be fixed. A configured `retry_budget_s`, including an older session's
300-second default, remains an additional cap on waits; it is not a wall-clock deadline. Existing sessions keep
their saved configuration; `~/.freehand/config.json` sets defaults for new sessions.

WebSocket failures can fall back to HTTPS; the terminal announces the switch and shows retry counts, waits and
diagnostics. Failed streamed blocks are removed together before a new attempt; completed tool results stay. Final
errors keep the provider's details.

### Reasoning effort

For providers with an effort field, Freehand sends the selected `reasoning_effort` unchanged. It does not
upgrade or downgrade levels to fit a model. An unsupported level can return a provider error; choose a supported
level explicitly. Provider-specific field names still differ. Models with only a thinking on/off switch do not
have a numeric or named effort control. For Chat Completions, `request_extra` remains an explicit wire override.

### Progress updates

Interactive sessions give brief progress updates by default: one short sentence
before the first tool call, then meaningful updates at findings, changes of direction or blockers, without narrating
internal deliberation. The extra instructions, messages and reminders use a few more tokens. Headless runs (`freehand -p`) and runs of the bare runtime leave it off
unless their config sets it.

The setting is `"progress_updates": true` in `~/.freehand/config.json` for new sessions, or in a session's
`config.json` before resuming it. Set it to `false` to disable it. Sessions created before it became the default
keep it off until it is turned on.

When enabled, the runtime also adds a reminder to an existing continuation request after five consecutive responses
without assistant text, or after at least one such response and 60 seconds without an update. A reminder re-arms both
thresholds; at most three are sent until the next assistant update. Each user turn starts fresh. Tool output and
reasoning do not count as progress reports. Reminders do not start extra model calls, interrupt running tools or
force the model to continue after a final reply. A long-running tool can delay the next opportunity to remind it.

The bash tool's schema always has a required `description` string, whether or not progress updates are on: a
brief, user-facing title in the person's language. The field asks for clear active voice, no repeated command text,
flags or paths, brief descriptions for simple commands and enough context for pipes or unfamiliar options. The
description never participates in command execution.
No extra inference request is needed, and no reasoning summary is required.

When disabled, neither the extra prompt nor new reminders are added; earlier conversation history is left intact.

### Optional context compaction

Context remains model-managed by default: Freehand does not summarize or remove history automatically.
To opt into rolling automatic summaries, add this object to `~/.freehand/config.json` for new sessions:

```json
{
  "compaction": {
    "enabled": true,
    "threshold_tokens": 100000,
    "reserve_tokens": 16384,
    "keep_recent_tokens": 20000
  }
}
```

| Key inside `compaction` | Default | Meaning |
|---|---|---|
| `enabled` | `false` | opt into automatic summaries; `false` preserves model-managed context |
| `threshold_tokens` | `null` | fixed absolute token threshold; `null` uses the model window minus reserve |
| `reserve_tokens` | `16384` | headroom below the model's context window, not the summary's output length |
| `keep_recent_tokens` | `20000` | recent tokens kept verbatim, rounded to safe message boundaries |
| `model_overrides` | `{}` | token-budget overrides keyed by exact `provider/model` |

When a context window is known, the effective threshold is the smaller of `threshold_tokens` and
`context_window - reserve_tokens`. Without a known window, set an explicit threshold. The check runs before
ordinary model requests; it triggers when context **exceeds** the threshold, not at a fixed percentage. The last
successful request's token usage plus estimates for subsequent messages is preferred; after edits or a model
switch, Freehand falls back to approximate character-based counting. This is not a precise tokenizer or a
hard upper bound, especially for images and non-English text. Use enough headroom for your workload.

The current model and provider generate a structured summary of older messages, updating any previous summary.
Recent messages retain their native API representation, including reasoning signatures. Tool calls stay with
their results. If a long task must be split, its early messages get a separate summary. The summarizer has no
tools and cannot receive live steering; messages typed during it remain queued for the task. This works with
Responses, Anthropic Messages and Chat Completions, including compatible gateways; it does not use a provider's
native compact endpoint or automatically select a different model.

Summaries are **lossy** and incur additional model usage, included in normal totals and marked as `compaction`
in the model-call journal. Thinking blocks are excluded from summary input; each older tool result is limited
to its first 2,000 characters. File paths and operations are retained through the summary, not inferred from
arbitrary shell commands. Unsuccessful, refused, incomplete, non-shrinking or cancelled summaries do not replace
the original context. With compaction enabled, a context-overflow error can trigger one compaction and retry;
a sole oversized message or history with no safe removable prefix can still overflow.

Before replacement, the entire original transcript is archived under
`<session>/log/outputs/compaction-*.json`. Conversation history in the interface is retained. The model's active
`transcript.json` becomes a summary user message followed by the recent native messages, and the model can still
edit it. Setting `enabled` back to `false` stops future automatic summaries; it does not undo past ones.

For different models, for example:

```json
{
  "compaction": {
    "enabled": true,
    "threshold_tokens": 100000,
    "model_overrides": {
      "anthropic/claude-opus-5-5": {
        "threshold_tokens": 150000,
        "keep_recent_tokens": 30000
      }
    }
  }
}
```

The Context settings page can save only new-session defaults, or apply to the current session and new defaults.
Changes to a running session take effect after its current turn. Terminal users can edit the defaults file for
new sessions, or the existing session's `config.json` while it is idle; the next turn reloads it. No main prompt,
tool description, or status-line format is changed by this setting.

### Credentials

A key is looked up by the name in `api_key_env`: first in the environment, then among the keys saved with
`freehand login openai`, `freehand login anthropic` or `freehand login --key-env NAME`. A saved key sits in
`auth.json`, which only your account can read; a key in the environment is passed on to every command the model
runs (unless `shell_environment_policy` leaves it out). `freehand status` shows which credentials are there without showing them.

### Commands, trust and hooks

Freehand has no sandbox: commands run with your account's permissions. See the
[security model](security.md).

| Key | Values | Default | Meaning |
|---|---|---|---|
| `shell_environment_policy` | object | inherit all | subprocess env policy: `inherit` (`all`/`core`/`none`), `ignore_default_excludes` (`false` scrubs `*KEY*`/`*SECRET*`/`*TOKEN*`), `exclude`, `include_only`, `set` |
| `hooks` | `{"<event>": [...]}` | none | user-only lifecycle hooks (`on_session_start`, `pre_bash`, `post_bash`, `post_turn`); non-zero `pre_bash` blocks the command |
| `model_catalog_url` | URL or `null` | `https://models.dev/api.json` | catalog used by `freehand models --sync` for context windows and pricing; `null` disables sync |
| `projects` | `{"<path>": "trusted" \| "untrusted"}` | none | your answers to "Do you trust the files in this folder?": whether its `AGENTS.md` and project skills are loaded |

See [Trust and permissions](usage.md#trust-and-permissions).

### Interface

| Key | Values | Default | Meaning |
|---|---|---|---|
| `theme` | `dark`, `light`, `auto` | asked of the terminal | written by `/theme`; `auto` asks the terminal at every start |
| `editor_mode` | `emacs`, `vim` | `emacs` | the input's keys; written by `/vim` |
| `mouse` | `true`, `false` | `true` | `false` leaves selection and scrolling to the terminal; written by `/mouse` |
| `show_thinking` | `titles`, `full`, `off` | `titles` | written by `/thinking` |
| `context_bar` | `line`, `wide`, `block` | `wide` | the shape of the context bar in the footer |
| `notify` | `bell`, `system`, `off` | `bell` | what happens when a turn longer than 30 seconds ends |
| `session_titles` | `auto`, `off` | `auto` | `auto` names a session after its first exchange, with one small call to its model (low effort, not counted in its cost); `off` keeps the first line of your first message. A name you give is never replaced |

## A session's own `config.json`

Each session directory has a `config.json` with the settings it runs with, copied from the above when it is
created. Its keys, with one line each, are under `_doc` in `DEFAULT_CONFIG`
([`runtime/agent.py`](../src/freehand/runtime/agent.py)): among them `max_turns`, `max_cost_usd`,
`pricing_per_token`, `context_window`, `tool_output_max_chars` and `writable_roots`. Edit it between runs to change
one session only.

## Environment variables

| Variable | Meaning |
|---|---|
| `FREEHAND_HOME` | where all of the above lives, instead of `~/.freehand` |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | API keys; any other name can be set with `api_key_env` |
| `VISUAL`, `EDITOR` | the editor `/context` and Ctrl-G open |
| `FREEHAND_INSTALL_SPEC` | for `install.sh`: what to install instead of the GitHub source, such as a local checkout |

An entry of `mcp_servers` is `{"command": "...", "args": [...], "env": {...}}` for a server started as a process,
or `{"url": "...", "headers": {...}}` for one over HTTP. `${NAME}` in `env` and `headers` values is read from the
environment at each call.

## There is no project configuration

A repository cannot change Freehand's settings: a file in it could point requests (and your key) at another
server, add a hook, or add an MCP server. What a repository can give the model is instructions
(`AGENTS.md`) and skills, and only in a folder you trust.
