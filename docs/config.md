# Configuration

Tenku keeps everything under `~/.tenku/` (or `$TENKU_HOME`).

| Path | Contents |
|---|---|
| `config.json` | your settings: the defaults of new sessions, and how the interface looks |
| `auth.json` | credentials (mode 0600): the ChatGPT sign-in and API keys saved with `tenku login` |
| `sessions/` | one directory per session |
| `models.json` | cached model list and context windows |
| `history` | what you typed, for the up arrow |

## `config.json`

One JSON object. Every key is optional. Slash commands write some of them (`/model`, `/effort`, `/theme`,
`/thinking`), and so does the question about trusting a folder.

A file that is not valid JSON stops Tenku at startup with the line and column of the mistake. It is never
replaced by defaults and never written over.

### Model and provider

| Key | Values | Default | Meaning |
|---|---|---|---|
| `provider` | `openai-responses`, `anthropic`, `openai-chat` | `openai-responses` | the API of new sessions; `--provider` overrides it for one |
| `model` | a model name | `gpt-6.1-sol`, or `claude-opus-5-5` with `anthropic` | written by `/model`; `--model` overrides it |
| `reasoning_effort` | `low` … `max`, or `null`: none sent | `null` | the connection's; `--effort` overrides it |
| `api_base` | a URL | the provider's own | where requests go; the OpenAI ones include `/v1` |
| `api_key_env` | a variable name | `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` | which key signs requests (see below) |
| `auth` | `auto`, `chatgpt`, `api_key`, `none` | `auto` | `auto` uses the ChatGPT sign-in when there is one, else the key |
| `request_extra` | an object | none | `openai-chat` only: extra fields for every request |
| `bash_timeout_s` | seconds | `120` | how long a command runs when the model does not say |
| `request_max_retries` | 0–100 | `4` | retries for HTTP 5xx and failed request connections |
| `stream_max_retries` | 0–100 | `5` | retries for interrupted responses |
| `unbounded_connection_retries` | boolean | `true` | keep waiting for a lost remote network until stopped |
| `stream_idle_timeout_ms` | milliseconds | `300000` | timeout waiting for response data |
| `retry_budget_s` | seconds or `null` | `null` | optional cap on accumulated retry waits, excluding request time |
| `mcp_servers` | `{"<name>": {...}}` | none | MCP servers, written by `tenku mcp add`: see [MCP servers](usage.md#mcp-servers) |
| `llamacpp_cache_files` | a count | `3` | sessions whose llama.cpp cache is kept on the server; `0`: none |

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
their saved configuration; `~/.tenku/config.json` sets defaults for new sessions.

The terminal shows retry counts, waits and diagnostics. Failed streamed blocks are removed together before a new
attempt; completed tool results stay. Final errors keep the provider's details.

### Reasoning effort

There is no built-in effort: with `null` no effort field is sent and the provider's server decides. `/model`
asks for the effort of the model switched to and `/effort` changes it; both keep it per model, as
`"model_options": {"<model>": {"reasoning_effort": "high"}}` in the connection's settings, which a new session on
that model starts with. For providers with an effort field, Tenku sends the selected `reasoning_effort` unchanged.
It does not upgrade or downgrade levels to fit a model. An unsupported level can return a provider error; choose a
supported level explicitly. Provider-specific field names still differ. Models with only a thinking on/off switch do not
have a numeric or named effort control, and are not asked about. For Chat Completions, `request_extra` remains an
explicit wire override. A llama.cpp server (`tenku login llamacpp`) is asked which efforts the model's chat template
takes (`chat_template_caps` in its `/props`); only those are offered and sent, as `reasoning_effort`, whatever the
model is called, and the session's `reasoning_levels` keeps the list. A server that lists none is not asked about,
and until you pick one the server's own default applies (many templates default to `high`). Picking an effort can
change the start of the prompt the template builds, so the server reads the whole conversation again once.

### Credentials

A key is looked up by the name in `api_key_env`: first in the environment, then among the keys saved with
`tenku login openai`, `tenku login anthropic` or `tenku login --key-env NAME`. A saved key sits in
`auth.json`, which only your account can read; a key in the environment is passed on to every command the model
runs (unless `shell_environment_policy` leaves it out). `tenku status` shows which credentials are there without showing them.

### Commands, trust and hooks

Tenku has no sandbox: commands run with your account's permissions. See the
[security model](security.md).

| Key | Values | Default | Meaning |
|---|---|---|---|
| `shell_environment_policy` | object | inherit all | subprocess env policy: `inherit` (`all`/`core`/`none`), `ignore_default_excludes` (`false` scrubs `*KEY*`/`*SECRET*`/`*TOKEN*`), `exclude`, `include_only`, `set` |
| `hooks` | `{"<event>": [...]}` | none | user-only lifecycle hooks (`on_session_start`, `pre_bash`, `post_bash`, `post_turn`); non-zero `pre_bash` blocks the command |
| `model_catalog_url` | URL or `null` | `https://models.dev/api.json` | catalog used by `tenku models --sync` for context windows and pricing; `null` disables sync |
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
([`runtime/agent.py`](../src/tenku/runtime/agent.py)): among them `max_turns`, `max_cost_usd`,
`pricing_per_token`, `context_window`, `tool_output_max_chars` and `writable_roots`. Edit it between runs to change
one session only.

## Environment variables

| Variable | Meaning |
|---|---|
| `TENKU_HOME` | where all of the above lives, instead of `~/.tenku` |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | API keys; any other name can be set with `api_key_env` |
| `VISUAL`, `EDITOR` | the editor `/context` and Ctrl-G open |

An entry of `mcp_servers` is `{"command": "...", "args": [...], "env": {...}}` for a server started as a process,
or `{"url": "...", "headers": {...}}` for one over HTTP. `${NAME}` in `env` and `headers` values is read from the
environment at each call.

## There is no project configuration

A repository cannot change Tenku's settings: a file in it could point requests (and your key) at another
server, add a hook, or add an MCP server. What a repository can give the model is instructions
(`AGENTS.md`) and skills, and only in a folder you trust.
