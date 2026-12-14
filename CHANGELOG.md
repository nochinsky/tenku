# Changelog

All notable changes to Tenku (and before it, Freehand) are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Near the context limit Tenku frees context by itself (`context_management`, on by default): at 80% of the window
  the output of all but the model's last 10 commands becomes a line naming the file that holds it, and if that
  leaves more than 60%, reasoning from before your latest message goes too. It never summarizes, and the model is
  told. With Qwen4-35B-A3B the model never cut its own context, and a session of two tasks filled a 204,800-token
  window; with it on, a session of four tasks finished in a 131,072-token window where one without it ran out.

### Changed
- The system prompt no longer tells the model to manage its context by editing its transcript; it only says how to
  view an image. Local models never did it unasked, and when asked they rewrote command output into summaries.
- The model is told that each bash command starts in the session's folder, that the status line no longer has a
  cost, and to do what the task asks without extras beyond it. With Qwen4-35B-A3B on llama.cpp this about halved
  the time of open-ended tasks (no `cd` to the folder before every command, less polishing after the work is done).
- Before saying it is done, the model is told to go through each point of the task again. In test runs the
  tasks it failed were mostly ones where it had done all but one part of what was asked.

### Removed
- The animation of the context bar when the model edited its context, and the line it left in the conversation.
  The bar still follows any edit, and your own `/context` edits still get their line.

## [0.7.0] - 2026-12-10

### Changed
- Tenku is now for local models only. It talks to one OpenAI-compatible Chat Completions server you run yourself
  (llama.cpp, vLLM, Ollama, LM Studio, a gateway), and `tenku connect [ADDRESS]` (`/connect` in a session) sets it
  up: its address, its key if it was started with one, and the model. A session started with nothing set up asks
  the same questions before anything is sent.
- A server's key is saved as `TENKU_API_KEY`; that variable in the environment comes first. A key saved under
  another name keeps working for a server whose `api_key_env` names it.
- `tenku models` lists what the server serves; `tenku status` shows the server, model and key without a request.
- `reasoning_effort` is also sent to gpt-oss models when no list of efforts comes from the server.

### Removed
- Sign-in with ChatGPT, `tenku login` and `tenku logout` (`/login`, `/logout`), the OpenAI Responses and Anthropic
  APIs, the OpenRouter and Gemini presets, `--provider` and `tenku models --sync`. A session made for one of those
  APIs cannot be continued.
- Costs and prices: the footer, `/usage`, `tenku stats`, exports and the model's status line show tokens only.
  The `--json` stream's `result.usage` no longer has `cost_usd`, so its `schema` is now 2. `max_cost_usd`,
  `pricing_per_token` and `model_catalog_url` are no longer read.

## [0.6.0] - 2026-12-09

### Added
- llama.cpp: how fast the server works. The footer shows the last reply's speed in tokens per second, `/usage` adds
  what the server read and wrote over the session and how fast, and a line says when a call missed the server's
  cache and read most of the conversation again, with how long that took.
- llama.cpp: a resumed session no longer makes the server read the whole conversation again. With the server
  started with `--slot-save-path` and one slot, the session's cache is saved on the server when an interactive
  session ends and restored when it is resumed. The last three sessions' caches are kept
  (`llamacpp_cache_files`).

### Fixed
- A session could get stuck after the model added an image to its context in a form a local server cannot read
  (a `file://` link instead of base64 data): llama.cpp answers that with HTTP 500, which was not taken as a
  rejected edit, so every later request failed the same way. A 500 (or 422) for a just-edited context now takes the
  edit back and tells the model, as a 400 always did.
- With Chat Completions (llama.cpp, vLLM, OpenRouter, Gemini), the system prompt shows the exact form of an image
  part, base64 data in `image_url.url`, which a local model would otherwise guess at.
- An image the model adds that is a link rather than image data is shown as such, not as "0 KB".
- A tool call whose arguments the model wrote badly (broken JSON, or not an object) blocked the session on
  llama.cpp: it refuses every later request over that call (HTTP 500). Such a call is now kept with `{}` as its
  arguments, its result says what the model sent, and a session already stuck on one is repaired.
- A conversation larger than a llama.cpp server's context is said to be full ("the context no longer fits"), not
  reported as an unknown error.
- A request a local server cannot read (HTTP 500 with its reason) is no longer tried four more times first.
- Text that is not valid Unicode (a file or folder name that is not UTF-8) in a message is sent with `?` in its
  place: the request was refused, and writing the call trace failed.

### Changed
- llama.cpp: while the server reads a long prompt, the activity line shows its progress ("Reading the conversation
  · 45% of 23.4K tokens") instead of waiting silently, and the connection no longer looks idle while it does.

## [0.5.0] - 2026-12-09

### Added
- llama.cpp: the reasoning efforts a model's chat template takes, as the server lists them in `/props`, are offered
  by `/model` and `/effort` and sent as `reasoning_effort`. Until one is picked nothing is sent and the server's
  default applies, as before. They are read when you log in, at each session start, and on `/model` for a router's
  model (which loads it).

## [0.4.0] - 2026-12-08

### Removed
- The service presets for DeepSeek, Moonshot Kimi, Alibaba Qwen, Z.ai and Zhipu GLM, MiniMax, xAI (Grok), Groq and
  Mistral. Their models are still reachable through OpenRouter. `tenku login` now offers OpenAI (ChatGPT plan or API
  key), Anthropic, OpenRouter, Gemini and llama.cpp; another local server such as vLLM is set as `openai-chat` with
  its `api_base` in `~/.tenku/config.json`. A setup with a removed service keeps working as a plain
  OpenAI-compatible one, without its vendor-specific effort fields.
- Gateway support: the `gateway` and `accounts` settings, and `/model` moving a session between APIs. A `gateway`
  entry left in `config.json` is ignored.
- WebSocket mode for OpenAI: a message sent while the model works is delivered at its next step, as with every other
  provider, instead of interrupting the reply it is writing.

## [0.3.2] - 2026-12-08

### Fixed
- A llama.cpp model's context size was not corrected after updating from 0.3.0: sessions kept the 1,048,576 it had
  cached until the next `tenku login llamacpp`. A session on a llama.cpp server now asks it for the current sizes
  when it starts (also catching a server restarted with another `--ctx-size`) and corrects the window.
- With a ChatGPT sign-in, the daily model-list refresh at the start of a session went to the session's server
  whatever it was, so a llama.cpp server or a gateway could be sent the ChatGPT access token. It now goes to
  OpenAI only.

## [0.3.1] - 2026-12-08

### Fixed
- `tenku login llamacpp` asks where the server is (it assumed `127.0.0.1:8080`); `--address` gives it.
- Setting up llama.cpp seemed to hang after the key: the server was asked with nothing on the screen for up to a
  minute. A line now says what is waited for (Esc stops it), the wait is 10 seconds, and an unreachable server or a
  refused key is said as such.
- A llama.cpp router's models got the context they were trained for (1,048,576 for Qwen4) instead of the one the
  server runs them with (its `--ctx-size`), and asking each model's context made the router load it.

## [0.3.0] - 2026-12-08

### Added
- `tenku login llamacpp` (also under /login): a local llama.cpp server at `http://127.0.0.1:8080/v1`. Its key is saved
  as `LLAMACPP_API_KEY`; you pick one of the models it serves, each model's context size is asked of the server, and
  no reasoning effort is sent or asked for, so the server's own settings apply.
- Switching models with `/model` asks for that model's reasoning effort, offering only the levels that change the
  request, with your last pick for it first. Picks are remembered per model; `/effort server` sends none.
- `install.sh`: one line installs Tenku (and uv and Python 3.14 when missing) from the newest GitHub release on
  macOS, Linux or WSL2; `--uninstall` removes it. Releases are published by pushing a version tag
  ([docs/releasing.md](docs/releasing.md)).

### Changed
- `tenku update` installs the newest GitHub release (with uv or pipx, whichever installed Tenku); a source checkout
  is still updated with `git pull`.
- A shorter README about using Tenku. Freehand's paper results, charts and citation are gone from the repository.
- There is no built-in reasoning effort (was `high`): until one is picked, none is sent and the provider decides.

### Fixed
- The model list of a llama.cpp server came back empty: its Ollama-style `"models"` list was read instead of `"data"`.

## [0.2.0] - 2026-12-03

The first release of Tenku, a personal fork of microsoft/FreeHand, branched at upstream commit `bea8d8b` (0.1.0
plus fixes). Verified live against the Anthropic API (Opus 5.5 and Fable 5.2); the OpenAI routes are covered by the
offline tests only.
Entries below this section's "Changed" and "Removed" lists are upstream's, under its old name.

### Changed
- Python 3.14 or later is required (was 3.10).
- All networking goes through httpx2 (`runtime/net.py`): model calls over HTTP and WebSocket, MCP servers and the
  ChatGPT sign-in. The hand-written WebSocket client (`runtime/wsclient.py`) and the urllib plumbing are gone.
- httpx2 is pinned to the 2.13 series, because cancelling a call relies on its internals.
- The Claude provider is Tenku's own code, like the others: it no longer uses Anthropic's `anthropic` SDK, which is
  no longer a dependency (nor are the packages it brought in, such as pydantic). A stream error event from the
  Messages API (such as `overloaded_error`) is now retried like a failed stream of the other APIs.
- Renamed Freehand to Tenku: the command (`tenku`), the Python package and distribution (`tenku`), the home folder
  (`~/.tenku`), the environment variables (`TENKU_HOME`, `TENKU_SESSION`, ...) and the Harbor adapter
  (`tenku.integrations.harbor:TenkuAgent`).
- A new terminal logo: the sky dome, one stroke from the horizon over the arc of the sky, in the sunset spectrum,
  with the slogan "Give the model the open sky." It replaces upstream's script "f".

### Removed
- Benchmark tooling: the Harbor adapter (`tenku.integrations.harbor`), container mode (`runtime/run.sh` and
  running `agent.py` as a script) and `docs/benchmarks.md`. The runtime no longer has to be stdlib-only or run
  on Python 3.9.
- Opt-in context compaction (`runtime/compaction.py` and the `compaction` setting): the model manages its own
  context by editing its transcript, and nothing summarizes it automatically. A full context ends the turn with
  `context_full`; `/context`, `/new` or a model with a larger window go on from there.
- The global instructions file `~/.tenku/AGENTS.md`: only a project's `AGENTS.md` files are loaded. Instructions
  for every session belong in the system prompt, `src/tenku/prompt.md`.
- Automatic session titles (an extra, uncounted model call after a session's first exchange) and the
  `session_titles` setting: a session is named by the first line of your first message until you `/rename` it.
- Progress updates (the extra "Progress updates" prompt section and the silence reminders, on by default in
  interactive sessions) and the `progress_updates` setting: the model gets the paper's prompt again.
- The required `description` field on every bash call: it only titled steps in the removed browser.
- Global skills (`~/.tenku/skills/`): skills now come only from a trusted project's `.agents/skills/` and
  `.tenku/skills/`. Personal instructions for every session stay in `~/.tenku/AGENTS.md`.
- The built-in `/review` command; `/init` is the one built-in message command left.
- Microsoft/upstream project boilerplate: translated READMEs, code of conduct, support and security policies, issue
  and pull request templates, the PyPI release and nightly live-provider workflows, the release checklist and
  `install.sh`. `freehand update` no longer reinstalls from upstream's GitHub URL; install from the fork's checkout.
- The browser interface (`freehand web`) and the Electron desktop app, with their tests, CI jobs and release
  workflow. Freehand is terminal-only. The `next_question` setting, used only by the browser, is gone too.

### Added
- README translations in Japanese, Korean, French and Spanish, next to the existing Simplified Chinese one. The English
  README remains the reference.
- PyPI package `freehand-ai` installation instructions and badge in the READMEs.

### Fixed
- Web settings now apply notification preference updates as soon as saving completes, even if Settings is closed before
  the request finishes.

## [0.1.0] - 2026-12-01

The first public release.

### Added
- An agent harness that leaves the decisions to the model: a runtime description of about 200 words, one `bash` tool
  whose timeout the model sets, and a transcript (`transcript.json`) the model edits to manage its own context. The
  model sees its context size, tokens, cost and elapsed time after every turn.
- Providers: ChatGPT sign-in (Plus or Pro), OpenAI, Anthropic, and OpenAI-compatible services and gateways, with
  presets for OpenRouter, Gemini, DeepSeek, Kimi, Qwen, Z.ai, MiniMax, xAI, Groq and Mistral; `freehand check` tests
  any of them.
- A terminal interface: streaming Markdown, interrupt and steering, sessions and resume, per-turn undo, model
  switching, cost and context display, and HTML export.
- Headless runs (`freehand -p`) with activity on stderr and the final summary on stdout.
- `freehand web`: the same sessions in a browser, with a workbench for files, changes, Git, worktrees, a terminal,
  bundled model brand icons, streamed reply images, and a web preview.
- A beta desktop app (Electron, identifier `com.microsoft.freehand`) around the browser interface, built from source
  (macOS Apple Silicon/Intel and Linux x64; Node 22.12 or later; native Windows coming soon).
- Skills, your own slash commands, `freehand mcp` for MCP servers reached from bash, and a `pre_bash` hook that can
  refuse a command.
- Folder trust: `AGENTS.md`, `CLAUDE.md` and project skills are loaded only in a folder you have trusted.
- Progress updates (on by default in interactive sessions, off in headless runs), optional fixed-threshold context
  compaction and optional next-question suggestions (off by default).
- Installation from GitHub source via `install.sh` and `freehand update` while PyPI publication is pending.
- English and Simplified Chinese READMEs (`README.md`, `README.zh-CN.md`) and third-party license notices
  (`THIRD_PARTY_NOTICES.md`).

### Security
- Freehand has no sandbox and no approval prompt: commands run with your permissions. See the
  [security model](docs/security.md), and [docs/container.md](docs/container.md) to run it in a container.
- Shared macOS/Linux tests, browser tests, Python 3.9 runtime checks, install checks, pinned workflow actions and
  desktop dependency audits gate PyPI and desktop releases.
