"""Release plumbing: one version everywhere, and `tenku update` picks the tool that installed Tenku."""
from __future__ import annotations

from pathlib import Path

import tenku
from tenku import cli
from tenku.runtime import agent


def test_the_runtime_reports_the_package_version():
    assert agent.VERSION == tenku.__version__


def test_update_uses_the_installer(tmp_path):
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "tenku" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    assert cli.update_command(tmp_path, pkg) is None                          # plain pip: no known source to pull
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert cli.update_command(tmp_path, pkg) == ["pipx", "upgrade", "tenku"]
    (tmp_path / "uv-receipt.toml").write_text("")
    assert cli.update_command(tmp_path, pkg) == ["uv", "tool", "upgrade", "tenku"]
    assert cli.update_command(tmp_path, Path(tenku.__file__)) is None     # this source checkout


