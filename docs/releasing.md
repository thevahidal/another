# Releasing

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

## One-time setup

Do this before merging the first release pull request. Step 1 is needed before the workflow first runs on `main`.

1. **GitHub, pull requests.** In the repository, open Settings → Actions → General → Workflow permissions, tick "Allow GitHub Actions to create and approve pull requests" and save.
2. **GitHub, environments.** Open Settings → Environments → New environment. Create two, `pypi` and `pypi-engine`. In both, under deployment branches, allow only `main`. Add yourself as a required reviewer if you want to approve each upload.
3. **PyPI, `another`.** Open Your projects → `another` → Manage → Publishing and add a GitHub publisher:

   | Field | Value |
   |---|---|
   | Owner | `thevahidal` |
   | Repository name | `another` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

4. **PyPI, `another-engine`.** The project does not exist yet, so open Publishing in your account sidebar and add a pending publisher with project name `another-engine`, the same owner, repository and workflow, and environment name `pypi-engine`. The first release creates the project. The name is not reserved until then.

No PyPI token is stored anywhere.

## First release

The manifest starts at 0.3.0 and the history before `bootstrap-sha` is ignored, so the first `feat:` commit on `main` gives 0.4.0. Older commits do not follow the format and will not be in the changelog. To describe them, edit the GitHub release after it is created. Remove `bootstrap-sha` from `release-please-config.json` after the release.

## When something goes wrong

- **CI does not run on the release pull request.** GitHub does not start workflows for pull requests opened with its built-in token. Close and reopen the pull request to run CI.
- **A build or upload failed.** Open the failed run and choose "Re-run failed jobs". Do not re-run all jobs: the release already exists, so nothing would be published.
- **PyPI rejects a file that already exists.** An upload stopped halfway. PyPI never accepts the same file twice, so release a new `fix:` version.
