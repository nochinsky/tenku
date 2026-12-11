# Configuration

Tenku keeps everything under `~/.tenku/` (or `$TENKU_HOME`).

| Path | Contents |
|---|---|
| `config.json` | your settings: the defaults of new sessions, and how the interface looks |
| `auth.json` | the server's API key saved with `tenku connect` (mode 0600) |
| `sessions/` | one directory per session |
| `models.json` | cached model list and context windows |
| `history` | what you typed, for the up arrow |

## `config.json`

One JSON object. Every key is optional. `tenku connect` and slash commands write some of them (`/connect`, `/model`,
`/effort`, `/theme`, `/thinking`), and so does the question about trusting a folder.

A file that is not valid JSON stops Tenku at startup with the line and column of the mistake. It is never
replaced by defaults and never written over.

### The server and the model

| Key | Values | Default | Meaning |
|---|---|---|---|
| `api_base` | a URL with `/v1` | none: `tenku connect` sets it | the Chat Completions server; `--api-base` for one session |
| `model` | a model name | none: the server's own | written by `tenku connect` and `/model`; `--model` overrides it |
| `reasoning_effort` | `low` … `max`, or `null`: none sent | `null` | the connection's; `--effort` overrides it |
| `api_key_env` | a variable name | `TENKU_API_KEY` | which key signs requests (see below) |
| `context_window` | tokens | what the server says | the context the model is told it has |
| `context_management` | `auto`, `off` | `auto` | at 80% of the window, cut old command output, then earlier reasoning |
| `max_output_tokens` | tokens | none: the server's | sent as `max_tokens` |
| `request_extra` | an object | none | extra fields for every request, over the ones Tenku sets |
| `bash_timeout_s` | seconds | `120` | how long a command runs when the model does not say |
| `request_max_retries` | 0–100 | `4` | retries for HTTP 5xx and failed request connections |
| `stream_max_retries` | 0–100 | `5` | retries for interrupted responses |
| `unbounded_connection_retries` | boolean | `true` | keep waiting for a lost remote network until stopped |
| `stream_idle_timeout_ms` | milliseconds | `300000` | timeout waiting for response data |
| `retry_budget_s` | seconds or `null` | `null` | optional cap on accumulated retry waits, excluding request time |
| `mcp_servers` | `{"<name>": {...}}` | none | MCP servers, written by `tenku mcp add`: see [MCP servers](usage.md#mcp-servers) |
| `llamacpp_cache_files` | a count | `3` | sessions whose llama.cpp cache is kept on the server; `0`: none |

`tenku connect` keeps each server's settings (`model`, `reasoning_effort`, `context_window`, `request_extra`, ...)
under `connections`, so connecting to a server used before brings them back; the active one's are also at the top
level, where everything reads them.

### Retries and recovery

Requests use exponential backoff starting at 200 ms with ±10% jitter. Server `Retry-After` seconds or HTTP dates
are respected without shortening a long delay. After HTTP retries, only server advice permits another batch of
5xx requests. Typed rate limits and interrupted streams use the stream retry count; quota, authentication and
invalid-request errors stop.

When a remote connection cannot be established, the default is to keep the turn alive: after request retries,
wait 5, 10, 20, 40, then 60 seconds between new batches. Stop interrupts the wait immediately. Set
`unbounded_connection_retries` to `false` for bounded unattended runs. A refused local endpoint stops after
three attempts so the missing server can be fixed. A configured `retry_budget_s`, including an older session's
300-second default, remains an additional cap on waits; it is not a wall-clock deadline. Existing sessions keep
their saved configuration; `~/.tenku/config.json` sets defaults for new sessions.

The terminal shows retry counts, waits and diagnostics. Failed streamed blocks are removed together before a new
attempt; completed tool results stay. Final errors keep the server's details.

### Reasoning effort

There is no built-in effort: with `null` no effort field is sent and the server decides. `/model` asks for the
effort of the model switched to and `/effort` changes it; both keep it per model, as
`"model_options": {"<model>": {"reasoning_effort": "high"}}` in the connection's settings, which a new session on
that model starts with. The selected level is sent unchanged as `reasoning_effort`; it is not upgraded or
downgraded to fit a model. A llama.cpp server is asked which efforts the model's chat template takes
(`chat_template_caps` in its `/props`); only those are offered and sent, whatever the model is called, and the
session's `reasoning_levels` keeps the list. Without such a list, only models known to take `reasoning_effort` (Qwen3
and later, gpt-oss) are asked about; models with only a thinking on/off switch are not. `request_extra` stays an
explicit override. Until you pick one the server's own default applies (many templates default to `high`). Picking
an effort can change the start of the prompt the template builds, so the server reads the whole conversation again
once.

### The server's key

Only a server started with a key (`--api-key`) needs one. It is looked up by the name in `api_key_env`
(`TENKU_API_KEY` unless set): first in the environment, then among the keys saved with `tenku connect`, which sit in
`auth.json`, which only your account can read. A key in the environment is passed on to every command the model runs
unless `shell_environment_policy` leaves it out. `tenku status` says where the key comes from without showing it.

### Commands, trust and hooks

Tenku has no sandbox: commands run with your account's permissions. See the
[security model](security.md).

| Key | Values | Default | Meaning |
|---|---|---|---|
| `shell_environment_policy` | object | inherit all | subprocess env policy: `inherit` (`all`/`core`/`none`), `ignore_default_excludes` (`false` scrubs `*KEY*`/`*SECRET*`/`*TOKEN*`), `exclude`, `include_only`, `set` |
| `hooks` | `{"<event>": [...]}` | none | user-only lifecycle hooks (`on_session_start`, `pre_bash`, `post_bash`, `post_turn`); non-zero `pre_bash` blocks the command |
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

## A session's own `config.json`

Each session directory has a `config.json` with the settings it runs with, copied from the above when it is
created. Its keys, with one line each, are under `_doc` in `DEFAULT_CONFIG`
([`runtime/agent.py`](../src/tenku/runtime/agent.py)): among them `max_turns`, `context_window`,
`tool_output_max_chars` and `writable_roots`. Edit it between runs to change
one session only.

## Environment variables

| Variable | Meaning |
|---|---|
| `TENKU_HOME` | where all of the above lives, instead of `~/.tenku` |
| `TENKU_API_KEY` | the server's key; another name can be set with `api_key_env` |
| `VISUAL`, `EDITOR` | the editor `/context` and Ctrl-G open |

An entry of `mcp_servers` is `{"command": "...", "args": [...], "env": {...}}` for a server started as a process,
or `{"url": "...", "headers": {...}}` for one over HTTP. `${NAME}` in `env` and `headers` values is read from the
environment at each call.

## There is no project configuration

A repository cannot change Tenku's settings: a file in it could point requests (and your key) at another
server, add a hook, or add an MCP server. What a repository can give the model is instructions
(`AGENTS.md`) and skills, and only in a folder you trust.
