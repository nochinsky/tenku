# Usage

## Commands

```bash
tenku connect          # the model server new sessions use: its address, its key if it has one, the model
tenku status           # the server, model and key new sessions would use (no request is made)
tenku models           # the models the server serves, with the context each runs with when it says
cd your/project
tenku                  # interactive session in this directory
tenku -c               # continue the last session here (--resume to pick one)
tenku -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
tenku -p "..." --json  # headless with one JSON event per line on stdout
tenku -c -p "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | tenku -p -  # headless: the task is read from standard input
tenku check            # a few small live requests that confirm the server works end to end
tenku --api-base http://127.0.0.1:8000/v1 --model <id>   # another server for this run only
tenku skills           # the skills a session here is told about
tenku mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
tenku sessions         # list (--all), `sessions export <id> [-o page.html]`, `sessions rm <id>`
tenku stats            # token use over the last 7 days, next to Codex and Claude Code from their local logs
tenku doctor           # offline environment and security self-check (no API calls)
tenku gc               # reclaim disk space under ~/.tenku (--days 30, --dry-run)
tenku update           # update to the newest release (a source checkout: git pull)
```

## The model server

Tenku talks to one OpenAI-compatible Chat Completions server: [llama.cpp](https://github.com/ggml-org/llama.cpp),
[vLLM](https://docs.vllm.ai/), [Ollama](https://ollama.com), [LM Studio](https://lmstudio.ai), a gateway such as
LiteLLM, or anything else that serves `/v1/chat/completions` with tool calls. The model must be able to call tools,
and the server must have tool calling on (llama.cpp: `--jinja`; vLLM: `--enable-auto-tool-choice` and the model's
`--tool-call-parser`).

`tenku connect [ADDRESS]` sets it up. The address is host:port or a URL, with or without `/v1`; a bare host gets
llama.cpp's port, 8080. Without one it asks, offering the last one given (`127.0.0.1:8080` the first time). Then it
asks for the key the server was started with (`--api-key`); Enter gives none, and with a key already saved Enter
keeps it (`--no-key` removes it). The key is saved in `~/.tenku/auth.json`, which only your account can read, under
the name `TENKU_API_KEY`; that variable in the environment comes first. Last, it asks the server which models it
serves; you pick one when there are several, and `/model` switches later.

A session started with nothing set up asks the same questions before anything is sent, and `/connect` asks them again
at any time; the session goes on with the server and model given. Each server's settings (model, effort, options)
are kept, so connecting to one used before brings them back. Every setting is in [config.md](config.md).

Tenku sends no temperature or sampling settings: the ones the server was started with apply. From a llama.cpp server
it reads the context each model runs with, which the model is told: a router's launch `--ctx-size` per `--parallel`
slot, or `/props` on a server of one model, never the larger size the model was trained for. Other servers are asked
through their model list (`context_length`, `max_model_len`); `context_window` in `~/.tenku/config.json` sets it by
hand.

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

There is no built-in reasoning effort. Until you pick one, none is sent and the server uses its own default; the
footer says `server effort`. Switching to a model with `/model` asks for its effort, offering only the levels that
change what is sent for that model, with the one you last picked for it first: the efforts a llama.cpp server says
the model's chat template takes (it lists them in `/props`), else `reasoning_effort` for the models known to take it
(Qwen3 and later, gpt-oss), else none. `/effort` changes it for the current model. Each pick is remembered per model,
so new sessions on that model start with it. A higher effort is not always better on a local server: with
Qwen4-35B-A3B and a 204,800-token window, `xhigh` filled the window with reasoning on long tasks and did worse than
the default `high`.

Tenku leaves the decisions to the model, so it works best with a strong one; a smaller model may do better in a
harness that decides more for it.

## In a session

The conversation scrolls up: your messages, the model's replies as rendered Markdown, a run of commands as one line
("Read 2 files, ran 3 shell commands"), and a line whenever the model edits its own context.

When the context reaches 80% of the window, Tenku cuts the output of all but the model's last 10 commands: each
becomes a line naming the file under the session's `log/outputs` that holds it, so the model can read it again.
If that is not enough, the model's reasoning from before your latest message (earlier tasks) goes too. Nothing is
summarized, the model is told, and a line in the conversation says how much was freed. The next reply starts
slower while a local server reads the shortened conversation; cuts come in chunks so that this is rare.
`"context_management": "off"` in `~/.tenku/config.json` turns it off. A command that failed
stays under that line with how it ended and the end of its output; Ctrl-O shows every command with all of its output.
While the model works, a line above the input names the command that is running and for how long. Below sit the
input and a footer with the model, context use and, with a llama.cpp server, the last reply's speed.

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
| `/trim` | free context: older command output becomes a pointer to a file holding it (next reply re-reads) |
| `/skills` | the skills this folder's sessions are told about |
| `/diff` | what the files changed since your last message (`/diff all`: the whole session; `/diff PATH` for one) |
| `/undo` | restore the files to before one of your messages, one turn at a time |
| `/copy` | copy the model's last reply as Markdown; `/copy N` the Nth from the end, `/copy code` a code block |
| `/fork` (or `/branch`) | go on in a copy of this session; it stays as it was (`--resume ID --fork` from the shell) |
| `/vim` | vim keys in the input, or the usual ones again (`editor_mode` in config) |
| `/mouse` | leave selection and scrolling to the terminal, or take them back (`mouse` in config) |
| `/export` | save the session as a self-contained web page |
| `/status`, `/usage` | model, server and key, context, token use, MCP servers and skills |
| `/new` (or `/clear`), `/rename` | start a fresh session (in the same folder, as trusted as this one), name this one |
| `/mcp` | your MCP servers; pick one to list its tools (`/mcp NAME`) |
| `/connect` | the model server: its address, its key (typed unseen; keep, replace or remove a saved one), the model |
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
stderr. The exit status is 0 when the run ended normally, 1 on an error, 2 when it could not start (no server set
up, no task) and 130 when interrupted.

- `-p -` reads the task from standard input. Standard input is read only when asked for like this.
- `-c -p TASK` sends TASK as the next message of the most recent session in this directory, and
  `--resume ID -p TASK` of a given one. The session keeps its server; `--model` and `--effort` apply to this run.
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
| `context_freed` | `cut`, `reasoning_dropped`, `tokens_before`, `tokens_after_est` | Tenku freed context |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a failed model call is tried again (its streamed text is sent again) |
| `result` | `status`, `summary`, `session`, `model`, `usage` | last |

`schema` is 2 (2 dropped `usage.cost_usd`). It goes up when an event changes its meaning or loses a field; new
events and new fields do not change it, so ignore what you do not know.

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
| `~/.tenku/auth.json` | the server's saved API key (mode 0600) |
| `~/.tenku/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.tenku/sessions/` | one directory per session: transcript, journal, call trace, its list of snapshots |
| `~/.tenku/snapshots/` | one repository per folder worked in, holding the snapshots of all its sessions |
| `~/.tenku/models.json` | cached model list and context windows |
