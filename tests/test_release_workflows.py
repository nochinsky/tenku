"""CI covers the supported platforms, and every workflow runs with least privilege and pinned actions."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def job(source, name):
    match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", source)
    assert match, f"Missing workflow job: {name}"
    return match.group(1)


def test_shared_checks_cover_supported_platforms():
    source = (WORKFLOWS / "ci.yml").read_text()
    assert "  workflow_call:\n" in source
    tests = job(source, "test")
    assert "os: [ubuntu-latest, macos-latest]" in tests
    assert 'python: ["3.14"]' in tests
    for command in ("pyflakes src tests", "pytest -q", "uv build"):
        assert command in tests
    assert "continue-on-error" not in source


def test_workflows_declare_least_privilege_permissions_and_pin_third_party_actions():
    sha_ref = re.compile(r"uses:\s+[\w.-]+/[\w.-]+@[0-9a-f]{40}\b")
    for path in sorted(WORKFLOWS.glob("*.yml")):
        source = path.read_text()
        assert re.search(r"(?m)^permissions:\n  contents: read\n", source), path.name
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith("- uses:") or stripped.startswith("uses:"):
                if "./.github/" in stripped:
                    continue
                assert sha_ref.search(stripped), (path.name, stripped)




def test_a_release_is_published_only_after_the_checks_pass_on_its_tag():
    source = (WORKFLOWS / "release.yml").read_text()
    assert 'tags: ["v*"]' in source
    assert "uses: ./.github/workflows/ci.yml" in job(source, "checks")
    release = job(source, "release")
    assert "needs: checks" in release and "contents: write" in release
    assert "src/tenku/__init__.py" in release and "CHANGELOG.md" in release      # tag = version, notes exist
    assert "gh release create" in release
