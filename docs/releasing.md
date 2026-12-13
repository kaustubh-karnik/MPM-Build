# Releasing a version

For maintainers. Pushing a tag such as `v0.2.0` starts [release.yml](../.github/workflows/release.yml), which:

1. checks that the tag is on `main` and that the version numbers and changelog agree with it
2. runs all of CI
3. builds the `api`, `web` and `sandbox` images for amd64 and arm64, with a list of their contents (SBOM) and a record of how they were built (provenance)
4. installs MPM from those images on both processor types and runs the checks in [backend/tests/smoke](../backend/tests/smoke)
5. names the images after the version, and `latest` too unless it is a pre-release
6. writes a **draft** GitHub release, which you publish by hand

If a step fails, no image gets the version's name. Fix the cause on `main`, then move the tag.

## Steps

1. In one pull request:
   - set `__version__` in `backend/app/__init__.py` to the version, without `-dev`
   - make sure `frontend/nextjs/package.json` and the `MPM_VERSION` defaults in `compose.release.yml` say the same
   - rename `## [Unreleased]` in `CHANGELOG.md` to `## [0.2.0] - YYYY-MM-DD`
2. Check it with `python scripts/release_notes.py v0.2.0`. It prints the release notes, or what is missing.
3. After the merge, tag that commit on `main`: `git tag v0.2.0 && git push origin v0.2.0`.
4. When the workflow is done, read the draft under **Releases** and publish it.
5. Start the next version on `main`: raise all three version numbers (with `-dev` in `__init__.py`) and add an empty `## [Unreleased]`.

## Only for the first release

- GitHub creates the three packages as **private**. Open each one under the account's **Packages** and make it public, or nobody else can download it.
- A fork publishes to its own account. Its users set `MPM_IMAGE_REGISTRY=ghcr.io/<account>` in `.env`.

## Scans

[security.yml](../.github/workflows/security.yml) looks for secrets in the whole history, runs CodeQL, and checks dependencies for known vulnerabilities: changed ones on each pull request, all of them every week. Dependabot opens update pull requests weekly.

CodeQL and the pull request check are free for public repositories only, so they are skipped while the repository is private. If a scan finds a real secret, **revoke it first**. Removing it from the code is not enough, because the history still has it.
