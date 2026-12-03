"""Release plumbing: one version everywhere, and `freehand update` picks the tool that installed Freehand."""
from __future__ import annotations

from pathlib import Path

import freehand
from freehand import cli
from freehand.runtime import agent


def test_the_runtime_reports_the_package_version():
    assert agent.VERSION == freehand.__version__


def test_update_uses_the_installer(tmp_path):
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "freehand" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    assert cli.update_command(tmp_path, pkg) is None                          # plain pip: no known source to pull
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert cli.update_command(tmp_path, pkg) == ["pipx", "upgrade", "freehand-ai"]
    (tmp_path / "uv-receipt.toml").write_text("")
    assert cli.update_command(tmp_path, pkg) == ["uv", "tool", "upgrade", "freehand-ai"]
    assert cli.update_command(tmp_path, Path(freehand.__file__)) is None     # this source checkout


