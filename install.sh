#!/bin/sh
# Install, update or remove Tenku (https://github.com/nochinsky/tenku) on macOS, Linux or WSL2.
#
#   curl -LsSf https://raw.githubusercontent.com/nochinsky/tenku/main/install.sh | sh
#   curl -LsSf https://raw.githubusercontent.com/nochinsky/tenku/main/install.sh | sh -s -- --version v0.3.0
#   curl -LsSf https://raw.githubusercontent.com/nochinsky/tenku/main/install.sh | sh -s -- --uninstall
#
# Tenku needs Python 3.14. uv (https://docs.astral.sh/uv/) installs it for Tenku alone, in your home folder, so
# nothing system-wide changes; uv itself is installed first when it is missing.
set -eu

REPO="${TENKU_REPO:-nochinsky/tenku}"
PYTHON="3.14"

say() { printf '%s\n' "$*"; }
fail() { printf 'tenku install: %s\n' "$*" >&2; exit 1; }

usage() {
    say "Usage: install.sh [--version TAG] [--uninstall]"
    say "  (no option)      install the newest release of Tenku, or update to it"
    say "  --version TAG    install that release (a tag such as v0.3.0; a branch name works too)"
    say "  --uninstall      remove Tenku; your sessions, settings and keys in ~/.tenku are kept"
}

version=""
uninstall=0
while [ $# -gt 0 ]; do
    case "$1" in
        --version) [ $# -ge 2 ] || fail "--version needs a tag, e.g. --version v0.3.0"; version=$2; shift 2 ;;
        --version=*) version=${1#*=}; shift ;;
        --uninstall) uninstall=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "unknown option: $1" ;;
    esac
done

case "$(uname -s)" in
    Linux|Darwin) ;;
    *) fail "Tenku runs on macOS and Linux. On Windows, run it inside WSL2 (PowerShell: wsl --install)." ;;
esac

fetch() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- "$1"
    else
        fail "curl or wget is needed to download Tenku"
    fi
}

if [ "$uninstall" = 1 ]; then
    if command -v uv >/dev/null 2>&1 && uv tool list 2>/dev/null | grep -q '^tenku '; then
        uv tool uninstall tenku
        say "Tenku is removed. Your sessions, settings and saved keys are still in ~/.tenku; delete that folder"
        say "to remove them too."
    else
        say "Tenku was not installed with uv, so there is nothing for this script to remove."
    fi
    exit 0
fi

if ! command -v uv >/dev/null 2>&1; then
    say "Installing uv, which installs Tenku and the Python it needs..."
    script=$(mktemp)
    trap 'rm -f "$script"' EXIT
    fetch https://astral.sh/uv/install.sh > "$script" || fail "could not download the uv installer"
    sh "$script" --quiet || fail "the uv installer failed"
    # where uv's installer puts it; this shell does not have it on PATH yet
    PATH="${XDG_BIN_HOME:-$HOME/.local/bin}:$HOME/.cargo/bin:$PATH"
    command -v uv >/dev/null 2>&1 || fail "uv was installed but cannot be found; open a new terminal and run this again"
fi

if [ -z "$version" ]; then
    version=$(fetch "https://api.github.com/repos/$REPO/releases/latest" \
        | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1) || true
    [ -n "$version" ] || fail "could not find the newest release of $REPO (is GitHub reachable?)"
fi

say "Installing Tenku $version..."
# The release's source archive: no git needed. --reinstall builds it again even when uv has it cached.
uv tool install --force --reinstall --python "$PYTHON" "tenku @ https://github.com/$REPO/archive/$version.tar.gz"

if ! command -v tenku >/dev/null 2>&1; then
    uv tool update-shell >/dev/null 2>&1 || true
    say ""
    say "Open a new terminal so that the tenku command is found (uv added its folder to your PATH)."
fi

say ""
say "Tenku $version is installed. Next:"
say "  tenku login               sign in with ChatGPT (Plus or Pro)"
say "  tenku login anthropic     or save an API key: also openai, openrouter, gemini, deepseek, ..."
say "  tenku login llamacpp      or use a local llama.cpp server"
say "  cd your/project && tenku  then start a session in a project folder"
say "Update later with: tenku update"
