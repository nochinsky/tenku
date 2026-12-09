# Security model

Tenku is a local tool that acts with your permissions. It has no sandbox and no approval prompt: you draw the
boundary around Tenku, and inside it every decision is the model's.

- **Commands run as you.** Every command the model runs can read and write any file your account can, use the
  network, and use your credentials (SSH keys, git, cloud CLIs). Nothing asks first, in the terminal or a headless
  run. A `pre_bash` hook in `~/.tenku/config.json` sees each command first and can refuse it.
- **For code you do not trust, use a container or a VM.** [container.md](container.md) has a Dockerfile
  and the commands to run Tenku in it on your project, reaching your model server, without the rest of your home
  directory.
- **Repository content is untrusted input.** The first time you start Tenku in a folder it asks whether you trust
  it. `AGENTS.md` (or `CLAUDE.md`) and project skills are loaded into the first message of a session **only** in a
  folder you have trusted. The model still reads whatever files and command output it asks for, and a hostile file
  or web page can try to steer it (prompt injection); without a sandbox, a steered model can do anything a command
  can.
- **Opening a folder runs nothing from it.** Tenku reads a folder (git's file list for `@` mentions, the snapshots
  `/undo` uses) without running hooks or commands a repository's own `.git/config` names.
- **Your environment is passed on.** Commands inherit your environment variables, API keys among them, unless
  `shell_environment_policy` in `config.json` leaves them out (`{"ignore_default_excludes": false}` drops every
  `*KEY*`, `*SECRET*` and `*TOKEN*` variable).
- **Undo is a convenience, not a backup.** `/undo` restores files in the working directory from per-turn snapshots.
  Files your `.gitignore` excludes, files over 1 MB, dependency and cache folders (`node_modules`, `.venv`, ...),
  anything outside the working directory and anything sent over the network are not covered.
- **Local files.** The model server's key, when it has one, is stored in `~/.tenku/auth.json` (mode 0600).
  Commands run as you, so they can read it too. Sessions in `~/.tenku/sessions/` are plain text and contain
  everything the model saw, including any secret a command printed.
- **MCP servers are yours.** They come from your own `config.json`, never from a repository, and a call runs with
  your permissions like any other command.
- **No telemetry, no cloud.** Tenku sends no analytics or usage reports and has no account. It makes requests only
  to the model server you connect and the MCP servers you add (and, for `tenku update`, to GitHub).
- **A content filter's refusal stops the turn.** When the server's content filter stops a response, nothing from
  that response is kept or run, and the request is not retried.

