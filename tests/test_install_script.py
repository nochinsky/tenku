"""install.sh, run with stand-ins for curl, uv and uname that record what they are asked: it installs the newest
release (or the one named) with uv, removes Tenku with --uninstall, and refuses what it cannot do."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "install.sh"
SHELLS = [s for s in ("sh", "dash", "bash") if shutil.which(s)]


def stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def run(tmp_path, *args, shell="sh", system="Linux", uv=True, tenku_on_path=True, release="v1.2.3"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "log"
    stub(bin_dir, "uname", f'echo {system}\n')
    installer = tmp_path / "uv-installer"
    stub(bin_dir, "curl", f'echo "curl $*" >> {log}\n'
                          f'case "$*" in *releases/latest*) echo \'{{"url": "x", "tag_name": "{release}",\'; '
                          f'echo \'"name": "Tenku"}}\' ;; *astral.sh*) cat {installer} ;; esac\n')
    stub(tmp_path, "uv-stub", f'echo "uv $*" >> {log}\ncase "$*" in "tool list") echo "tenku v1.2.3" ;; esac\n')
    # what uv's own installer does: put uv in ~/.local/bin, which the running shell does not have on PATH
    installer.write_text(f'mkdir -p "$HOME/.local/bin" && cp {tmp_path / "uv-stub"} "$HOME/.local/bin/uv"\n')
    if uv:
        shutil.copy(tmp_path / "uv-stub", bin_dir / "uv")
    if tenku_on_path:
        stub(bin_dir, "tenku", "exit 0\n")
    for tool in ("sh", "sed", "head", "grep", "mktemp", "rm", "cat", "mkdir", "cp"):
        os.symlink(shutil.which(tool), bin_dir / tool) if not (bin_dir / tool).exists() else None
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path / "home")}
    done = subprocess.run([shutil.which(shell), str(SCRIPT), *args], env=env, capture_output=True, text=True,
                          timeout=30)
    return done, (log.read_text() if log.exists() else "")


@pytest.mark.parametrize("shell", SHELLS)
def test_installs_the_newest_release_with_uv(tmp_path, shell):
    done, log = run(tmp_path, shell=shell)
    assert done.returncode == 0, done.stderr
    assert "curl -fsSL https://api.github.com/repos/nochinsky/tenku/releases/latest" in log
    assert ("uv tool install --force --reinstall --python 3.14 "
            "tenku @ https://github.com/nochinsky/tenku/archive/v1.2.3.tar.gz") in log
    assert "Tenku v1.2.3 is installed." in done.stdout and "tenku connect" in done.stdout


def test_a_named_version_skips_the_lookup(tmp_path):
    done, log = run(tmp_path, "--version", "v0.9.0")
    assert done.returncode == 0, done.stderr
    assert "releases/latest" not in log and "archive/v0.9.0.tar.gz" in log


def test_uv_is_installed_first_when_missing(tmp_path):
    done, log = run(tmp_path, uv=False)
    assert done.returncode == 0, done.stderr
    assert "curl -fsSL https://astral.sh/uv/install.sh" in log and "uv tool install" in log


def test_the_path_is_set_up_when_tenku_is_not_found(tmp_path):
    done, log = run(tmp_path, tenku_on_path=False)
    assert done.returncode == 0 and "uv tool update-shell" in log and "Open a new terminal" in done.stdout


def test_uninstall_removes_tenku_and_keeps_its_data(tmp_path):
    done, log = run(tmp_path, "--uninstall")
    assert done.returncode == 0 and "uv tool uninstall tenku" in log and "tool install" not in log
    assert "~/.tenku" in done.stdout


def test_refuses_windows_unknown_options_and_a_missing_release(tmp_path):
    done, _ = run(tmp_path, system="MINGW64_NT-10.0")
    assert done.returncode != 0 and "WSL2" in done.stderr
    done, _ = run(tmp_path, "--bogus")
    assert done.returncode != 0 and "unknown option: --bogus" in done.stderr
    done, log = run(tmp_path, release="")
    assert done.returncode != 0 and "could not find the newest release" in done.stderr and "tool install" not in log
