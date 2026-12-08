# This fork and upstream

This repository, **Tenku**, is a personal fork of [microsoft/FreeHand](https://github.com/microsoft/FreeHand), branched at
upstream commit **`bea8d8b`** (2026-12-03, version 0.1.0 plus fixes). It keeps upstream's MIT license and Microsoft's
copyright notice ([LICENSE](../LICENSE)); the paper that describes the design is
[arXiv 2612.02442](https://arxiv.org/abs/2612.02442).

## What this fork removed, and why

| Removed | Why |
|---|---|
| Browser interface (`freehand web`: `server.py`, `control.py`, `daemon.py`, `web/`) | terminal-only fork |
| Workbench (`workbench*.py`, `gitflow.py`, `terminals.py`, `terminal_child.py`) | files/Git/terminal panels of the browser UI |
| Next-question suggestions (`suggestions.py`, `next_question` setting) | browser-only feature |
| Electron desktop app (`desktop/`) and its release workflow | terminal-only fork |
| Model icons (`modelicons.py`, `model-icons.json`) | only the browser drew them |
| Connection-profile web API in `connections.py` | only `switch_provider` (behind `freehand login`) is used |
| "No project" workspaces and worktree records in `session.create` | only the browser created them |
| Translated READMEs, code of conduct, support/security policies, issue/PR templates | Microsoft project boilerplate |
| PyPI release and nightly live-provider workflows, `docs/releasing.md`, `install.sh` | publish/install upstream's package |
| Harbor benchmark adapter (`integrations/`), container mode (`runtime/run.sh`), `docs/benchmarks.md`, the Python 3.9 / stdlib-only rule for `runtime/` | not benchmarking; Python 3.14+ and libraries allowed |
| Opt-in context compaction (`runtime/compaction.py`) | the model manages its own context |
| Hand-written networking: urllib HTTP, `runtime/wsclient.py` (WebSocket) | replaced by httpx2 in `runtime/net.py`; an upstream fix to the transport will not apply as is |
| Service presets for DeepSeek, Moonshot Kimi, Alibaba Qwen, Z.ai / Zhipu GLM, MiniMax, xAI, Groq and Mistral, and their vendor-specific effort fields | kept: OpenAI, Anthropic, OpenRouter, Gemini, llama.cpp; the rest are reached through OpenRouter. Model-family rules (reasoning sent back, Mistral tool IDs) stay |
| Gateway support (`gateway` setting, `docs/gateway.md`, `accounts`, `/model` switching APIs mid-session and the transcript conversion behind it) | no gateway is used |
| WebSocket mode for the Responses API (`send_ws`, mid-reply steering, the HTTPS fallback, `httpx2[ws]`) | OpenAI only; a queued message reaches the model at its next step instead |
| The `anthropic` SDK in the Claude provider | own request and stream reader on httpx2, like the other providers |
| Progress updates (`runtime/progress.py`) and the bash `description` field | extra instructions for the model; descriptions only served the browser |
| Automatic session titles, global `~/.tenku/AGENTS.md` and `~/.tenku/skills/`, `/review` | hidden model call; instructions and skills are per project |
| The README's paper material (benchmark tables, charts, video, citation), `docs/assets/`, `THIRD_PARTY_NOTICES.md` | Freehand's results, not this fork's; still in upstream's README. An upstream README change does not apply here: the README is this fork's own |

The fork was also renamed: `freehand` → `tenku` everywhere (package `src/tenku/`, command, `~/.tenku`, `TENKU_*`
variables). An upstream fix's paths say `src/freehand/...`; `git cherry-pick` usually follows the rename, and when it
does not, `git show <commit> | sed 's/freehand/tenku/g' | git apply -3` applies it to `src/tenku/...`.

`tenku update` (upstream's `freehand update`) no longer reinstalls from upstream's GitHub URL (that would replace the fork with upstream). Install
the fork from its checkout with `uv tool install -e .`; `tenku update` then says to `git pull`.

Everything else is upstream's code, changed only where a removal or the points above needed it (`git log bea8d8b..`
lists every change).

## Bringing in fixes from upstream

The agent loop and providers (`src/tenku/runtime/`, upstream's `src/freehand/runtime/`) are where upstream fixes matter most, and they are almost
untouched here, so they usually apply cleanly:

```bash
git remote add upstream https://github.com/microsoft/FreeHand.git   # once
git fetch upstream
git log --oneline bea8d8b..upstream/main -- src/freehand/runtime src/freehand/session.py src/freehand/ui.py  # upstream paths
git cherry-pick <commit>          # one fix at a time; skip anything under web/, desktop/, server.py, control.py
uv run pyflakes src tests && uv run pytest -q
```

Avoid merging `upstream/main` wholesale: it would bring the removed browser and desktop code back. After picking
fixes, record the newest upstream commit you reviewed here so the next look starts from it.

Last upstream commit reviewed: `bea8d8b`.
