# Releasing

People who installed Tenku with `install.sh` get releases, not every commit: the script installs the newest
GitHub release, and `tenku update` moves to a newer one. A release is published by pushing a version tag.

1. On `main`, with CI green, set the new version in both places, which must match:
   `__version__` in `src/tenku/__init__.py` and `VERSION` in `src/tenku/runtime/agent.py`.
2. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [0.3.0] - YYYY-MM-DD` and start a new empty
   `## [Unreleased]` above it. That section becomes the release notes.
3. Commit, push, then tag and push the tag:

   ```bash
   git commit -am "Release 0.3.0" && git push
   git tag v0.3.0 && git push origin v0.3.0
   ```

The tag starts `.github/workflows/release.yml`: it runs the CI checks on the tagged commit, checks that the tag
matches `__version__` and that the changelog has the section, and publishes the release with those notes. If a
check fails nothing is published; fix it on `main`, then move the tag (`git tag -f v0.3.0 && git push -f origin
v0.3.0`) or use the next version.

Versions follow [Semantic Versioning](https://semver.org): `0.3.1` for fixes, `0.4.0` for new features.
