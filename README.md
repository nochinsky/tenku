# Tenku

**A minimal coding agent for local models that leaves the decisions to the model.**

Tenku gives a language model a short description of where it is, one tool (`bash`) and control over its own
context: it sees how full its context is after every step and decides itself what to keep. Everything else,
like reading files, running tests, calling MCP servers or planning, the model does with bash.

It runs against a model server you start yourself: [llama.cpp](https://github.com/ggml-org/llama.cpp),
[vLLM](https://docs.vllm.ai), [Ollama](https://ollama.com), [LM Studio](https://lmstudio.ai) or anything else that
speaks the OpenAI-compatible Chat Completions API. There is no account, no sign-in and no cloud service.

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

Uninstalling keeps your sessions, settings and saved key in `~/.tenku`; delete that folder to remove them too.

## Start a model server

Any of these, on this machine or another one on your network. The model must be able to call tools, and the
server must have tool calling on:

```bash
llama-server -m your-model.gguf --jinja -c 65536      # llama.cpp: listens on 127.0.0.1:8080
vllm serve Qwen/Qwen3-Coder-30B-A3B-Instruct --enable-auto-tool-choice --tool-call-parser qwen3_coder
                                                      # vLLM: 127.0.0.1:8000; the parser depends on the model
OLLAMA_CONTEXT_LENGTH=65536 ollama serve              # Ollama: 127.0.0.1:11434
lms server start                                      # LM Studio: 127.0.0.1:1234
```

Give the server as much context as your memory allows: the model works in it, and a coding session fills a small
window quickly.

## Connect

```bash
tenku connect 127.0.0.1:8080        # or 192.168.1.20:8000, or a URL; with no address it asks
```

Tenku asks for an API key, which only a server started with one (`--api-key`) needs: press Enter for none. Then it
lists the server's models for you to pick from, and on llama.cpp reads the context size each one runs with. A key
is kept in `~/.tenku/auth.json`, which only your account can read; `TENKU_API_KEY` in the environment comes first.
`tenku status` shows what is set up, `tenku models` what the server serves. A session started with nothing set up
asks the same questions, and `/connect` asks them again from inside a session.

Tenku sends no temperature or sampling settings, so the server's own apply, and a reasoning effort only once you
pick one with `/effort`.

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
- [Configuration](docs/config.md): `~/.tenku/config.json`, servers, hooks, MCP servers
- [Security](docs/security.md) and [running in a container](docs/container.md)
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

Tenku's own changes are under [Apache 2.0 + NO CLAUDE](LICENSE): Apache 2.0 terms for everyone except Anthropic.
Tenku is a fork of Microsoft's [Freehand](https://github.com/microsoft/FreeHand); the code that comes from it stays
under Microsoft's MIT license, kept in [LICENSE-FREEHAND](LICENSE-FREEHAND). [docs/upstream.md](docs/upstream.md)
records what changed and how to bring in fixes from it; this fork works with local models only. Not affiliated with
Microsoft.
