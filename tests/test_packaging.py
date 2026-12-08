"""Release plumbing: one version everywhere, and `tenku update` installs the newest release with the tool that
installed Tenku."""
from __future__ import annotations

from pathlib import Path

import tenku
from tenku import cli
from tenku.runtime import agent


def test_the_runtime_reports_the_package_version():
    assert agent.VERSION == tenku.__version__


def test_update_installs_the_release_with_the_installer(tmp_path):
    pkg = tmp_path / "lib" / "python3.14" / "site-packages" / "tenku" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    source = "https://github.com/nochinsky/tenku/archive/v9.0.0.tar.gz"
    assert cli.update_command(tmp_path, pkg, "v9.0.0") is None                # plain pip: no record of its source
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert cli.update_command(tmp_path, pkg, "v9.0.0")[:3] == ["pipx", "install", "--force"]
    assert cli.update_command(tmp_path, pkg, "v9.0.0")[-1] == source
    (tmp_path / "uv-receipt.toml").write_text("")
    assert cli.update_command(tmp_path, pkg, "v9.0.0") == [
        "uv", "tool", "install", "--force", "--reinstall", "--python", "3.14", f"tenku @ {source}"]
    assert cli.update_command(tmp_path, Path(tenku.__file__), "v9.0.0") is None     # this source checkout


def installed(monkeypatch, tmp_path):
    """Make Tenku look installed by uv, and record what `tenku update` would run."""
    pkg = tmp_path / "lib" / "python3.14" / "site-packages" / "tenku" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    (tmp_path / "uv-receipt.toml").write_text("")
    monkeypatch.setattr(tenku, "__file__", str(pkg))
    monkeypatch.setattr(cli.sys, "prefix", str(tmp_path))
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/" + name)
    ran = []
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: ran.append(cmd) or 0)
    return ran


def test_update_moves_to_a_newer_release_only(monkeypatch, tmp_path, capsys):
    ran = installed(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "latest_release", lambda: "v" + tenku.__version__)
    assert cli.cmd_update(None) == 0 and ran == []
    assert f"Tenku {tenku.__version__} is the newest release." in capsys.readouterr().out
    monkeypatch.setattr(cli, "latest_release", lambda: "v99.0.0")
    assert cli.cmd_update(None) == 0
    assert ran[0][:3] == ["uv", "tool", "install"] and ran[0][-1].endswith("/archive/v99.0.0.tar.gz")
    assert "to v99.0.0" in capsys.readouterr().out


def test_update_says_when_github_cannot_be_reached(monkeypatch, tmp_path, capsys):
    ran = installed(monkeypatch, tmp_path)

    def offline():
        raise OSError("network is unreachable")
    monkeypatch.setattr(cli, "latest_release", offline)
    assert cli.cmd_update(None) == 1 and ran == []
    assert "network is unreachable" in capsys.readouterr().err


def test_a_source_checkout_is_updated_with_git(capsys):
    assert cli.cmd_update(None) == 0
    assert "update it with git pull" in capsys.readouterr().out


def test_versions_compare_as_numbers():
    assert cli.version_key("v0.10.0") > cli.version_key("0.9.3") and cli.version_key("v1.2.3") == (1, 2, 3)
