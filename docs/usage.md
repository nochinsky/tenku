# Usage

## Commands

```bash
tenku login            # Continue with ChatGPT: requests count toward your ChatGPT plan (Plus or Pro)
tenku login anthropic  # or save an API key instead (also: login openai); it is asked for, never an argument
tenku status           # which credentials are there
cd your/project
tenku                  # interactive session in this directory
tenku -c               # continue the last session here (--resume to pick one)
tenku -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
tenku -p "..." --json  # headless with one JSON event per line on stdout
tenku -c -p "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | tenku -p -  # headless: the task is read from standard input
tenku check            # a few small live requests that confirm the sign-in works end to end
tenku --provider anthropic        # Claude through the Anthropic API (ANTHROPIC_API_KEY)
tenku --provider openai-chat --api-base https://openrouter.ai/api/v1 --model <id> --api-key-env OPENROUTER_API_KEY
tenku models           # the models you can use (--provider for another provider's, --sync to refresh catalog)
tenku skills           # the skills a session here is told about
tenku mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
tenku sessions         # list (--all), `sessions export <id> [-o page.html]`, `sessions rm <id>`
tenku stats            # token use over the last 7 days, next to Codex and Claude Code from their local logs
tenku doctor           # offline environment and security self-check (no API calls)
tenku gc               # reclaim disk space under ~/.tenku (--days 30, --dry-run)
tenku update           # update to the newest release (a source checkout: git pull)
```

Without a ChatGPT sign-in, the OpenAI API key is used: `OPENAI_API_KEY`, or the one saved with
`tenku login openai`. With nothing to sign in with, an interactive session opens on the choices (continue with
ChatGPT, paste an OpenAI or an Anthropic API key, OpenRouter, Gemini, llama.cpp, or how to set up another local
server) and sends nothing until one is there; a pasted key is typed unseen and kept in `~/.tenku/auth.json` only.
`/login` brings the same list back at any time.

## Providers

| Provider | Flag | Credentials |
|---|---|---|
| OpenAI Responses (default) | none | `tenku login` (ChatGPT plan), `tenku login openai` or `OPENAI_API_KEY` |
| Anthropic Messages | `--provider anthropic` | `tenku login anthropic` or `ANTHROPIC_API_KEY` |
| OpenAI-compatible Chat Completions | `--provider openai-chat --api-base <url> --api-key-env <VAR>` | the variable you name, or `tenku login --key-env <VAR>` |

Claude subscriptions cannot be used; Claude models need an API key. OpenRouter and Gemini are presets of the last
row: `tenku login openrouter`, `tenku login gemini`. Another local server that speaks Chat Completions, such as
[vLLM](https://docs.vllm.ai/) or Ollama, is the last row too: `"provider": "openai-chat"` and `"api_base"` (its
address with `/v1`, e.g. `http://127.0.0.1:8000/v1`) in `~/.tenku/config.json`, and `tenku login --key-env <VAR>`
if it needs a key.

A [llama.cpp](https://github.com/ggml-org/llama.cpp) server: `tenku login llamacpp` asks where it is (host:port or
a URL; `127.0.0.1:8080` the first time, then the last one given; `--address` gives it on the command line), then
for the key it was started with (`--api-key`; any text if it has none), saved as `LLAMACPP_API_KEY`. It asks the
server which models it serves (you pick one when there are several; `/model` switches later) and the context each
runs with, which the model is told: a router's launch `--ctx-size` per `--parallel` slot, or `/props` on a server
of one model, never the larger size the model was trained for. Start the server with `--jinja`, which tool calls
need. Tenku sends no temperature or sampling settings to it: the ones the server was started with apply. Reasoning
effort is the server's own default until you pick one; `/model` and `/effort` offer the efforts the server says the
model's chat template takes (llama.cpp lists them in `/props`), and none when it lists none.

While a llama.cpp server reads a long prompt, the line above the input shows how far it is ("Reading the conversation
· 45% of 23.4K tokens"); the server reports it as it goes (`return_progress`), which also keeps the connection from
looking idle on a prompt that takes minutes.

llama.cpp says how long each reply took. The footer shows the last reply's speed (`62 tok/s`), `/usage` how many
tokens the server read and wrote over the session and how fast, and a line in the conversation says when a call
missed the server's cache: when it read most of the conversation again, at least 4,096 tokens, taking 5 seconds or
more. That happens on the first call of a resumed session, after the model edits the start of its context, after
another effort is picked, and when the server was restarted or evicted the session for another one.

The first of those can be avoided. Start the server with `--slot-save-path DIR` (and one slot, `--parallel 1`, the
default), and when an interactive session that talked to it ends (quit, `/new`, `/resume`), Tenku has the server
write the session's cache to a file in that folder; resuming the session reads it back before your first message,
in seconds instead of the minutes it takes to read a long conversation again. A file holds every token of the
context and can take gigabytes, so only the last three sessions' caches are kept, in `tenku-1.bin` to `tenku-3.bin`
(`llamacpp_cache_files` in `~/.tenku/config.json` changes how many; `0` turns it off). A cache is not restored when
the server runs another model file or context size than it was saved with. A router (several models) or a server
with more slots is left alone: there is no telling which slot held the session.

There is no built-in reasoning effort. Until you pick one, none is sent and the provider's server uses its own
default; the footer says `server effort`. Switching to a model with `/model` asks for its effort, offering only the
levels that change what is sent for that model, with the one you last picked for it first. `/effort` changes it
for the current model. Each pick is remembered per model, so new sessions on that model start with it.

Tenku leaves the decisions to the model, so it works best with a strong one; a smaller model may do better in a
harness that decides more for it.

`"provider": "anthropic"` in `~/.tenku/config.json` makes a provider the default, and so does
`tenku login anthropic --default`. The first credential you add decides it by itself. A saved key is kept in
`~/.tenku/auth.json`, which only your account can read; a key in the environment is passed on to commands.
Every setting is in [config.md](config.md).

## In a session

The conversation scrolls up: your messages, the model's replies as rendered Markdown, a run of commands as one line
("Read 2 files, ran 3 shell commands"), and a line whenever the model edits its own context. A command that failed
stays under that line with how it ended and the end of its output; Ctrl-O shows every command with all of its output.
While the model works, a line above the input names the command that is running and for how long. Below sit the
input and a footer with the model, context use and cost (with a llama.cpp server, the last reply's speed).

| Key | What it does |
|---|---|
| Enter | send; while the model works, the message is delivered at its next step |
| ↑, ↓ | go through what you sent; past the newest, back to what you were typing |
| ↑ on an empty input, while the model works | take back the last queued message before the model reads it |
| Ctrl-R | search what you sent (also while the model works); the pick goes in the input |
| Ctrl-F | find words in the conversation: Enter or `n` older, `N` newer, Esc closes |
| Alt-↑, Alt-↓ (Ctrl-↑, Ctrl-↓) | go to your previous or next message in the conversation |
| End | back to the newest, after scrolling |
| Alt-P | switch model |
| Ctrl-L | draw the screen again |
| Alt+Enter, Ctrl-J | new line (Shift+Enter too, in terminals that tell it apart) |
| Ctrl-G, Ctrl-X Ctrl-E | write the message in `$VISUAL` or `$EDITOR`; what is saved comes back to send |
| Ctrl-Z | suspend to the shell; `fg` brings it back |
| Esc, Ctrl-C | stop the turn (the model call and the running command); the model keeps what it had written |
| Esc Esc | clear the input (↑ brings it back), or rewind to before one of your messages |
| Ctrl-V | paste an image (or drag an image file in) |
| Ctrl-O | show the commands' output in full (a running one as it comes), and fold it again |
| PgUp, PgDn | scroll the conversation |
| Ctrl-D | quit; the conversation stays in the terminal's scrollback (while the model works, a second Ctrl-D) |
| `?` | list the shortcuts |

Type `/` for commands and `@` for files (the model reads a file itself if it wants to). A long paste is shown
collapsed. Start a line with `!` to run a command yourself and share its output with the model; `!!` runs it without
sharing.

| Command | What it does |
|---|---|
| `/model`, `/effort`, `/thinking`, `/theme`, `/resume` | arrow-key pickers; `/model` also takes a name it does not list |
| `/theme auto` | follow the terminal's background, asked at every start |
| `/resume` keys | Ctrl-A every folder's sessions, Ctrl-R rename, Ctrl-D delete (to `~/.tenku/trash`) |
| `/init` | ask the model to write an AGENTS.md for this repository |
| `/context` | open the model's editable transcript in `$EDITOR` |
| `/skills` | the skills this folder's sessions are told about |
| `/diff` | what the files changed since your last message (`/diff all`: the whole session; `/diff PATH` for one) |
| `/undo` | restore the files to before one of your messages, one turn at a time |
| `/copy` | copy the model's last reply as Markdown; `/copy N` the Nth from the end, `/copy code` a code block |
| `/fork` (or `/branch`) | go on in a copy of this session; it stays as it was (`--resume ID --fork` from the shell) |
| `/vim` | vim keys in the input, or the usual ones again (`editor_mode` in config) |
| `/mouse` | leave selection and scrolling to the terminal, or take them back (`mouse` in config) |
| `/export` | save the session as a self-contained web page |
| `/status`, `/usage` | model, credentials, context, token use, MCP servers and skills |
| `/new` (or `/clear`), `/rename` | start a fresh session (in the same folder, as trusted as this one), name this one |
| `/mcp` | your MCP servers; pick one to list its tools (`/mcp NAME`) |
| `/login` | continue with ChatGPT or paste an API key (typed unseen) |
| `/logout` | remove the ChatGPT sign-in or a saved key; asks which when there are several |
| `/help`, `/quit` (or `/exit`) | commands by group and the keys; leave |

A word after `/` that is no command is not sent to the model: Tenku says so and offers the closest one.

A turn longer than 30 seconds rings the terminal bell when it ends; set `"notify": "system"` (macOS notification) or
`"off"` in `~/.tenku/config.json`.

## What the model is given

Two places, nothing else:

- **The system prompt**, [`src/tenku/prompt.md`](../src/tenku/prompt.md) (seven lines), plus one sentence in
  interactive sessions saying a person is on the other side. It is copied into each new session, so a change applies
  to sessions started after it.
- **The first message** of a session, which carries the environment (cwd, OS, shell, date, git root), every
  `AGENTS.md` from the repository root down to the current directory (`CLAUDE.md` where a directory has no
  `AGENTS.md`), one line per project skill, and the names of your MCP servers. The `AGENTS.md` files and skills are
  only loaded in a folder you trust.

Instructions are per project: put them in the project's `AGENTS.md` (`/init` writes one). There is no global
instructions file; `~/.tenku/AGENTS.md` is not read. Something that should hold in every session, in every
project, belongs in the system prompt: edit `src/tenku/prompt.md` in your checkout. With an editable install
(`uv tool install -e .`) the change applies to new sessions right away; otherwise reinstall. Keep in mind that the
prompt is part of the repository, so anything you put there is committed (and public if the repository is).

## Skills

A skill is a directory with a `SKILL.md` that opens with its name and description (the
[Agent Skills](https://agentskills.io) format):

```markdown
---
name: release
description: Cut a release: bump the version, tag, build, publish.
---
1. ...
```

Skills belong to a project: Tenku looks in `.agents/skills/` and `.tenku/skills/` of the repository and of the
current directory, and only in a folder you trust. There are no global skills (see [What the model is given](#what-the-model-is-given) for instructions that
should hold in every session). The model is told each skill's name,
description and path, and reads the file itself when a task matches; nothing of a skill is in the context until
then. `tenku skills` (or `/skills`) lists what a session is told about. Without skills the first message is what
it was. `/NAME` (a skill's name) asks the model to use that skill.

### Your own commands

A Markdown file in `~/.tenku/commands/` (and, in a folder you trust, in `.tenku/commands/` of the repository)
is a command named after it: `/fix-issue 42` sends the text of `fix-issue.md`,
with `42` put in at `$ARGUMENTS` (or after the text). A `description:` between `---` lines at the top is shown in
the `/` menu. It sends a message as you would type it; Tenku's own commands keep their names.

## MCP servers

Tenku gives the model one tool, bash, and MCP does not change that: a server is reached with a command.

```bash
tenku mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/notes   # a server started as a process
tenku mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'   # one over HTTP
tenku mcp                      # list them; `tenku mcp remove NAME` removes one
tenku mcp tools files          # a server's tools, one line each
tenku mcp tools files read_file   # one tool with its description and input schema
tenku mcp call files read_file '{"path": "todo.md"}'
```

Servers are kept under `mcp_servers` in `~/.tenku/config.json`. `${NAME}` in `--env` and `--header` values is
read from the environment at each call, so a token does not have to be in the file.

A session whose first message is sent while servers are set up is told their names and the `tools` and `call`
commands, nothing more. The model lists a server's tools when it wants them, so no tool description is in the
context before that, and a session without servers starts as it always did.

A server is started (or connected to) for each call, with your permissions, like any other command. Tools are all
this client asks a server for; a server's own requests (sampling, roots, elicitation) are declined. A repository cannot add servers.

## Headless runs

`tenku -p TASK` works on one task and prints the model's summary on stdout; what it does on the way goes to
stderr. The exit status is 0 when the run ended normally, 1 on an error or a reached usage limit, 2 when it could
not start (no credentials, no task) and 130 when interrupted.

- `-p -` reads the task from standard input. Standard input is read only when asked for like this.
- `-c -p TASK` sends TASK as the next message of the most recent session in this directory, and
  `--resume ID -p TASK` of a given one. The session keeps its provider; `--model` and `--effort` apply to this run.
- Nobody is asked whether to trust the folder, so a folder you have not trusted runs without its `AGENTS.md` and
  project skills, and stderr says so when it has them.

With `--json`, stdout carries one JSON object per line instead:

| `type` | Fields | When |
|---|---|---|
| `session` | `schema`, `id`, `path`, `version`, `resumed` | first |
| `model_call` | `turn` | before each request to the model |
| `text`, `reasoning` | `delta` | as the reply or a reasoning summary streams |
| `tool_start` | `name`, `args` | before a tool runs |
| `tool_end` | `name`, `result` | after it |
| `context_edit` | counts before and after, `when` | the model (or you) edited the transcript |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a failed model call is tried again (its streamed text is sent again) |
| `result` | `status`, `summary`, `session`, `model`, `usage` | last |

`schema` is 1. It goes up when an event changes its meaning or loses a field; new events and new fields do not
change it, so ignore what you do not know.

## Trust and permissions

Tenku has no sandbox and does not ask before a command runs. Every command the model runs, and every MCP server it
calls, does whatever your account can do: read and write any of your files, use the network, push with your git
credentials. That is by design: you draw the boundary around Tenku, not inside it. For a repository or a task
you do not trust, run Tenku in a container or a VM ([container.md](container.md) has a ready setup).

The first interactive start in a folder asks whether you trust it; the answer is kept per repository under `projects`
in `~/.tenku/config.json`. Trust decides one thing: whether the folder's `AGENTS.md` (or `CLAUDE.md`) and its
project skills (`.agents/skills/`, `.tenku/skills/`) go into the first message of a session. A folder you have
not trusted cannot add instructions to the model that way. It does not limit what commands can do.

What still keeps a mistake small:

- **Undo.** `/undo` and rewinding restore the working directory's files from per-turn snapshots (below). They do not
  undo anything outside it, anything a command sent over the network, or a `git push`.
- **Environment.** `shell_environment_policy` in `config.json` keeps variables out of commands, for example
  `{"ignore_default_excludes": false}` to leave out every `*KEY*`, `*SECRET*` and `*TOKEN*` variable
  ([config.md](config.md)).
- **Hooks.** A `pre_bash` hook in `config.json` sees every command first and can refuse it, which is where a policy
  of your own goes (for example, no `git push`).

See the [security model](security.md).

## Undo

Before each of your messages the files are snapshotted into a private repository for the folder, shared by its
sessions, in `~/.tenku/snapshots/` (in a git repository it reads the project's own objects instead of copying
them, and never writes to your repository, index or branches); `/undo` restores them, one turn at a time. Files your `.gitignore` excludes are not
snapshotted, nor are files over 1 MB (data, media, archives) or folders that can be made again (`node_modules`,
`.venv`, `venv`, `__pycache__`, tool caches); a file left out once stays out for the session. The snapshot is taken
while the model is first called, so it does not hold the model up; the model's first command waits for it. Undo
is off when the working directory is your home directory.

## Files

| Path | Contents |
|---|---|
| `~/.tenku/auth.json` | credentials (mode 0600): the ChatGPT sign-in and saved API keys |
| `~/.tenku/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.tenku/sessions/` | one directory per session: transcript, journal, call trace, its list of snapshots |
| `~/.tenku/snapshots/` | one repository per folder worked in, holding the snapshots of all its sessions |
| `~/.tenku/models.json` | cached model list and context windows |

## Prices

The cost shown to you and to the model comes from a built-in table of list prices
(`PRICING` in [`runtime/agent.py`](../src/tenku/runtime/agent.py), with the date each block was read). Providers
change prices; when the table is out of date, set `pricing_per_token` in a session's `config.json`. A model the table
does not know shows no cost rather than a wrong one. With a ChatGPT sign-in the figure is what the tokens would cost
at API prices, not what you are charged.
