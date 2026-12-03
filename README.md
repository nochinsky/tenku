<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-header-dark.svg?v=bold-2">
    <img src="docs/assets/readme-header-light.svg?v=bold-2" alt="Freehand. Give the model a freehand!" width="640">
  </picture>
</p>

<p align="center">
  <a href="https://arxiv.org/abs/2612.02442"><img alt="arXiv" src="https://img.shields.io/badge/arXiv-2612.02442-FF4A4A?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=0B0B0C"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10+-D43DD0?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0C"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-3A78FF?style=for-the-badge&labelColor=0B0B0C"></a>
</p>

# Freehand

> **This is a personal, terminal-only fork of [microsoft/FreeHand](https://github.com/microsoft/FreeHand).** The
> browser interface, the desktop app and the release tooling were removed; see [docs/upstream.md](docs/upstream.md)
> for what changed and how to bring in fixes from upstream. Everything below describes the harness as it is here.

**An agent harness that leaves the decisions to the model.**

Freehand gives a frontier model a runtime description of about 200 words, one `bash` tool, and control over its own
context. Against Codex, Claude Code, Gemini CLI, OpenCode, Pi and DeepSeek Harness, on five benchmarks with three model
families, it scored highest and cost least in every setting we ran, and it was fastest on average.

**Use it with a frontier model.** Freehand leaves the decisions to the model, so it pays off when the model can make
them well: with weaker models, traditional harnesses still do better ([Results](#results)).

[Quick start](#quick-start) · [Paper](https://arxiv.org/abs/2612.02442) · [Architecture](docs/architecture.md) ·
[Usage](docs/usage.md) · [Configuration](docs/config.md) · [Gateways](docs/gateway.md) ·
[Benchmarks](docs/benchmarks.md) · [Security](docs/security.md) · [Changelog](CHANGELOG.md)

> Alpha. **Freehand has no sandbox:** the model's commands run with your permissions and nothing asks first. Use a
> container or VM for code you do not trust ([how](docs/container.md)), and read the
> [security model](docs/security.md).

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="Freehand versus first-party harnesses, OpenCode, Pi and DeepSeek Harness, averaged over five benchmarks with GPT-6-astra and Claude Opus 5.5: best mean score (63.2%), lowest mean cost per task ($3.23) and fastest mean normalized time per task (31.7 minutes).">
</p>

## Install

Supported platforms: **macOS and Linux**, including Linux under WSL2. Freehand is a terminal program only.

Install the command from your checkout with [uv](https://docs.astral.sh/uv/), editable, so that a `git pull` or an
edit in the checkout is what the command runs:

```bash
cd ~/Projects/freehand
uv tool install --python 3.12 -e .
```

To work on Freehand itself, see [Development](#development).

## Quick start

### Terminal

```bash
freehand login            # Continue with ChatGPT (Plus or Pro); or an API key: freehand login openai | anthropic
cd your/project
freehand                  # interactive session in this directory
freehand -c               # continue the last session here
freehand -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
```

Every command, key, slash command and setting is in [docs/usage.md](docs/usage.md) and
[docs/config.md](docs/config.md).

## The idea

https://github.com/user-attachments/assets/ed6a45ba-9923-444d-b872-0a55e5368f16

The Bitter Lesson holds that knowledge built into AI systems helps at first and is eventually outgrown by general
methods. Mainstream harnesses build in a great deal: prompts prescribe how to approach a task, tool suites and
timeouts fix how to act, and threshold compaction decides what to remember, all before the model has seen the task.
For weaker models these presets are a crutch; for frontier models they become a cage. Freehand follows one rule:
**give the model a shell, its own memory, and a meter, and let it decide everything else.**

<p align="center">
  <img src="docs/assets/harness-overview.png" width="900"
       alt="Mainstream harnesses (Codex, Claude Code, Gemini CLI, OpenCode, Pi) give the model detailed instructions, 20+ preset tools, runtime reminders and auto-compaction at a fixed threshold. Freehand gives it a runtime description of about 200 words and one bash tool with model-set timeouts, and the model prunes its own history.">
</p>

| Decision | Typical harness | Freehand |
|---|---|---|
| How to approach the task (strategy) | rules, workflows and reminders in a long system prompt | a purely descriptive runtime prompt, with no rules |
| What tools to use (execution) | dozens of pre-designed tools | one `bash` tool, from which the model builds what the task needs |
| How long a command runs (execution) | fixed timeouts and poll intervals | the model sets each command's timeout and can run jobs detached |
| What stays in context (memory) | automatic compaction at a fixed threshold | the model manages its own context at runtime |

Before the task begins the model sees about 0.35K tokens and one tool. After every turn it also sees its own meter:
context size, tokens (with the cached share), cost and elapsed time.

The model-facing side stays this small on purpose. The human-facing side is a terminal interface with streaming Markdown,
interrupt, sessions and resume, per-turn undo, model switching, cost and context display, and HTML export.

## Results

Across 11 settings (five benchmarks with GPT-6-astra, Claude Opus 5.5 and Gemini 4 Carbon), Freehand had the highest
score and the lowest cost in every one, and the shortest mean time per task. Against the first-party harnesses it
scored 5.1 points higher at 49% lower cost, and it also beat OpenCode, Pi, DeepSeek Harness and the bash-only
mini-swe-agent. In a controlled side-by-side rerun on the same machines and API endpoints, each of the other harnesses
took 17–62% longer.

| Benchmark | Model | Freehand (score · cost per task) | First-party harness (score · cost per task) |
|---|---|---|---|
| Terminal-Bench 4 | GPT-6-astra | **57.1%** · **$3.12** | Codex 54.6% · $5.88 |
| | Claude Opus 5.5 | **61.9%** · **$3.38** | Claude Code 54.9% · $4.91 |
| | Gemini 4 Carbon | **57.1%** · **$8.76** | Gemini CLI 49.5% · $13.72 |
| Terminal-Bench Science | GPT-6-astra | **63.8%** · **$7.71** | Codex 58.1% · $12.99 |
| | Claude Opus 5.5 | **55.2%** · **$8.16** | Claude Code 54.3% · $12.86 |
| Agents' Last Exam | GPT-6-astra | **67.5%** · **$1.92** | Codex 63.6% · $4.45 |
| | Claude Opus 5.5 | **66.5%** · **$1.16** | Claude Code 62.2% · $2.29 |
| OSWorld 2.1 | GPT-6-astra | **76.2%** · **$3.96** | Codex 68.3% · $14.94 |
| | Claude Opus 5.5 | **80.1%** · **$2.09** | Claude Code 74.9% · $7.49 |
| AutomationBench | GPT-6-astra | **49.5%** · **$0.56** | Codex 44.8% · $0.89 |
| | Claude Opus 5.5 | **54.4%** · **$0.19** | Claude Code 47.9% · $0.27 |

With lower-tier models the order reverses. On Terminal-Bench 4 the first-party harness scores higher with GPT-6 Sol
(Codex 34.9% vs. 29.2%), Claude Sonnet 5.5 (Claude Code 41.6% vs. 34.9%) and DeepSeek V4.1 Flash (DeepSeek Harness
28.9% vs. 23.8%). Freehand is built for frontier models; with a smaller model, that model's first-party harness may
serve you better.

The other baselines, ablations and analysis are in the paper; [docs/benchmarks.md](docs/benchmarks.md) shows how to
run the benchmarks with Freehand.

## Models and providers

| Provider | How to sign in |
|---|---|
| OpenAI (default) | `freehand login`, with a ChatGPT Plus or Pro plan, or `freehand login openai` with an API key |
| Anthropic | `freehand login anthropic`, then `freehand --provider anthropic` |
| Any OpenAI-compatible Chat Completions API | `freehand --provider openai-chat --api-base <url> --api-key-env <VAR>` |
| A gateway such as LiteLLM, for GPT, Claude and Gemini behind one key | [docs/gateway.md](docs/gateway.md) |

`/model` switches the model, and the provider with it, in a running session.

## Security

Freehand is a local tool that acts with your permissions. It has no sandbox and no approval prompt: you draw the
boundary around Freehand, and inside it every decision is the model's.

- Commands run as you, with your files, network, credentials and environment variables.
- For code you do not trust, use a container or VM: [docs/container.md](docs/container.md).
- Repository content is untrusted input. `AGENTS.md` and project skills load only in folders you have trusted.
- No telemetry. Freehand talks only to the model service and MCP servers you configure.

The full model, including undo and local files, is in [docs/security.md](docs/security.md).

## Development

```bash
cd ~/Projects/freehand
uv sync --extra dev
uv run pyflakes src tests      # must print nothing
uv run pytest -q               # offline, against scripted fake model APIs
```

How the harness works, and where to change what, is in [docs/architecture.md](docs/architecture.md). The rules for a
change (for you and for coding agents) are in [AGENTS.md](AGENTS.md).

## Citation

Freehand comes from this paper; cite it for the design and the benchmark results:

```bibtex
@article{zeng2026freehand,
  title  = {Freehand: The Bitter Lesson Comes to Agent Harnesses},
  author = {Zeng, Zezi and Zhao, Yuke and Tian, Muzhao and Yang, Yifan and Dai, Qi and Liu, Bei and Qiu, Kai
            and Zhuang, Bohan and Zhu, Jihua and Luo, Chong},
  journal = {arXiv preprint arXiv:2612.02442},
  year   = {2026}
}
```

## Trademarks

This fork is not affiliated with or endorsed by Microsoft, OpenAI, Anthropic or Google. ChatGPT, Codex, Claude,
Claude Code, Gemini and Gemini CLI are trademarks of their owners and are named here only to describe compatibility.

## License

MIT, as upstream; Microsoft's copyright notice stays. See [LICENSE](LICENSE).
