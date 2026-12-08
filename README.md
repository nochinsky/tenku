# Tenku

**A coding agent for your terminal that leaves the decisions to the model.**

Tenku gives a language model a short description of where it is, one tool (`bash`) and control over its own
context: it sees how full its context is after every step and decides itself what to keep. Everything else,
like reading files, running tests, calling MCP servers or planning, the model does with bash.

It works with ChatGPT plans, the OpenAI and Anthropic APIs, OpenRouter, Gemini, DeepSeek and other
OpenAI-compatible services, and local models on a [llama.cpp](https://github.com/ggml-org/llama.cpp) server.

> **Tenku has no sandbox.** The model's commands run as you, with your files, network and credentials, and nothing
> asks before they run. Use it in projects you trust, or in a container or VM ([how](docs/container.md)).

## Install

On macOS, Linux, or Windows inside [WSL2](https://learn.microsoft.com/windows/wsl/install):

```bash
curl -LsSf https://raw.githubusercontent.com/nochinsky/tenku/main/install.sh | sh
```

The script installs [uv](https://docs.astral.sh/uv/) if you don't have it, then the newest release of Tenku with
the Python it needs (3.14), in your home folder. Nothing system-wide changes and no admin rights are needed.

```bash
tenku update                                        # update to the newest release
curl -LsSf https://raw.githubusercontent.com/nochinsky/tenku/main/install.sh | sh -s -- --uninstall   # remove it
```

Uninstalling keeps your sessions, settings and saved keys in `~/.tenku`; delete that folder to remove them too.

## Sign in

Pick one:

```bash
tenku login                 # your ChatGPT Plus or Pro plan (opens the browser)
tenku login anthropic       # an API key: also openai, openrouter, gemini, deepseek, kimi, qwen, xai, groq, mistral, ...
tenku login llamacpp        # a llama.cpp server: asks where it is (127.0.0.1:8080 by default)
```

Keys are asked for without being shown and kept in `~/.tenku/auth.json`, which only your account can read.
`tenku status` shows what is set up.

For llama.cpp, start the server with `--jinja` (tool calls need it) and give its address, such as
`192.168.1.20:8080`. Tenku lists the models it serves for you to pick from and reads the context size each runs
with; it sends no temperature, sampling or reasoning settings, so the server's own apply.

## Use

```bash
cd your/project
tenku                              # a session in this folder
tenku -c                           # continue the last one here
tenku -p "fix the failing test"    # without the interface: the result is printed at the end
```

In a session, type what you want done. A few commands:

| | |
|---|---|
| `/model` | switch the model; you are asked for its reasoning effort |
| `/effort` | change the reasoning effort of the current model |
| `/undo` | put back the files as they were before your last message |
| `/diff` | the file changes since your last message (`/diff all`: since the start) |
| `/help` | everything else |

Esc stops the model; Enter while it works sends a message it reads at its next step.

## More

- [Usage](docs/usage.md): every command, key and slash command
- [Configuration](docs/config.md): `~/.tenku/config.json`, providers, hooks, MCP servers
- [Security](docs/security.md) and [running in a container](docs/container.md)
- [Gateways](docs/gateway.md) such as LiteLLM, for several model families behind one key
- [Changelog](CHANGELOG.md)

## Development

```bash
git clone https://github.com/nochinsky/tenku && cd tenku
uv sync --extra dev
uv run pyflakes src tests       # lint; prints nothing
uv run pytest -q                # offline tests
uv tool install -e .            # the tenku command runs this checkout
```

How the code fits together: [docs/architecture.md](docs/architecture.md). Rules for changes, for people and coding
agents: [AGENTS.md](AGENTS.md). Publishing a release: [docs/releasing.md](docs/releasing.md).

## License

MIT. Tenku is a fork of Microsoft's [Freehand](https://github.com/microsoft/FreeHand), whose copyright notice
stays in [LICENSE](LICENSE); [docs/upstream.md](docs/upstream.md) records what changed and how to bring in fixes
from it. Not affiliated with Microsoft, OpenAI, Anthropic or Google.
