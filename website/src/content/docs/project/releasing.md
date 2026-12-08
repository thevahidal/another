---
title: Releasing
description: How versions are chosen and published to PyPI.
---

`another` and `another-engine` are always released together, with the same version.

1. Merge work into `main` with [conventional commits](https://www.conventionalcommits.org).
2. [release-please](https://github.com/googleapis/release-please) opens a release pull request and keeps it up to date. It contains the new version and the changelog.
3. Merge that pull request when you want to release. `.github/workflows/release.yml` then creates the tag and the GitHub release, builds both packages and publishes them to PyPI, engine first.

Never edit versions by hand. The release pull request updates both `pyproject.toml` files, `engine/Cargo.toml`, both lock files and the engine version that `another[native]` installs.

## Commit messages

| Commit | Before 1.0 | From 1.0 |
|---|---|---|
| `fix:`, `perf:`, `docs:` | 0.4.0 → 0.4.1 | 1.0.0 → 1.0.1 |
| `feat:` | 0.4.0 → 0.5.0 | 1.0.0 → 1.1.0 |
| `feat!:`, `fix!:` (breaking) | 0.4.0 → 0.5.0 | 1.0.0 → 2.0.0 |
| `ci:`, `test:`, `chore:`, `refactor:` | no release | no release |

Other messages are ignored. If you squash a pull request, its title becomes the commit message, so the title must follow this format.

To choose a version yourself, such as 1.0.0, put `Release-As: 1.0.0` in the body of a commit such as `chore: release 1.0.0`.

## Publishing setup

Check these if publishing stops working or the repository moves.

- **GitHub, pull requests.** Settings → Actions → General → Workflow permissions has "Allow GitHub Actions to create and approve pull requests" ticked.
- **GitHub, environment.** Settings → Environments has one named `pypi`. Both packages are published from it.
- **GitHub, docs site.** Settings → Pages → Source is "GitHub Actions". `.github/workflows/docs.yml` needs it to deploy this site.
- **PyPI.** `another` and `another-engine` each have a GitHub publisher under Manage → Publishing, with the same values:

  | Field | Value |
  |---|---|
  | Owner | `thevahidal` |
  | Repository name | `another` |
  | Workflow name | `release.yml` |
  | Environment name | `pypi` |

No PyPI token is stored anywhere.

## When something goes wrong

- **CI does not run on the release pull request.** GitHub does not start workflows for pull requests opened with its built-in token. Close and reopen the pull request to run CI.
- **A build or upload failed.** Open the failed run and choose "Re-run failed jobs". Do not re-run all jobs: the release already exists, so nothing would be published.
- **PyPI rejects a file that already exists.** An upload stopped halfway. PyPI never accepts the same file twice, so release a new `fix:` version.
