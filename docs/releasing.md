# Releasing Freehand

## Required checks

The tag-triggered PyPI release calls [the shared CI workflow](../.github/workflows/ci.yml) from the selected release
commit. The publishing job uses `needs: checks`, so a failed or cancelled check prevents publication. It does not
reuse a green result from a different commit on `main`.

The shared checks include:

- macOS and Linux on Python 3.10 and 3.14: Python lint, offline tests and a Linux wheel build;
- standard-library runtime imports on Python 3.9;
- installation through `install.sh` on Linux.

These checks use fake model providers; they do not need model API credentials. Real-provider compatibility checks
are a separate, optional nightly workflow and are not release gates.

## Platform targets

macOS and Linux, including Linux under WSL2. Freehand is a terminal program only.

## Before publishing

1. Review the release diff and update the changelog.
2. In repository settings, configure the PyPI trusted publisher for `release.yml` and the `pypi` environment;
   restrict release-tag creation and configure any required environment reviewers. These settings are not created
   by the workflow files.
3. Push the matching `vX.Y.Z` tag only when publication is intended. The workflow re-runs the shared checks,
   verifies the tag against the package version, builds and publishes.
4. On a clean machine, verify installation, sign-in, a small task, interrupt/resume and uninstall.

Do not treat local partial test results as a substitute for the complete release checks.
