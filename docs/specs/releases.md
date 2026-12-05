# Spec: stable and beta releases from GitHub releases

Status: implemented on `feature/releases` (2026-12-05), not yet used for a release.

## Today

- Two Home Assistant add-on repositories, one per branch: `https://github.com/mrk-its/can2mqtt` (`main`, stable) and
  `https://github.com/mrk-its/can2mqtt#dev` (beta). The Supervisor reads `config.yaml` from the branch: its `version`
  decides whether an update is offered, `image: mrkits/image-{arch}-can2mqtt` where it is pulled from (tag = version).
- A release is two separate steps: a "bump ver" commit on the branch (`config.yaml` `version`, e.g. `0.2.13-b7` ->
  `0.2.13-b8`), and a run of `publish.yml`, which builds and pushes the images with `home-assistant/builder@master`
  (`--amd64 --aarch64`). `publish.yml` already runs on `release: published` (and by hand, `workflow_dispatch`), but
  nothing ties the build to the version bump.
- Problems:
  - the version and the image are published by separate steps in either order; a pushed bump announces a version whose
    image may not exist yet (the install then fails pulling it);
  - nothing runs pytest before publishing (`test.yml` only test-builds the image, and isn't required by `publish.yml`);
  - two CHANGELOG sources: `changelog.yml` rewrites `CHANGELOG.md` on `main` from GitHub release notes
    (`changelog-from-release`), while `CHANGELOG.md` is written by hand on `dev`;
  - `arch:` lists `i386`, which isn't built: an i386 system is offered an add-on without an image;
  - `home-assistant/builder@master` is unpinned: a change there can break a release;
  - `pyproject.toml` has its own, stale version (`0.2.3`);
  - stable lags far behind (`main` `0.2.9`, `dev` `0.2.13-b8`), partly because promoting is manual work.

## Goal

One action publishes a release: creating a GitHub release. A pre-release goes to the beta channel, a release to
stable. The channel's `config.yaml` gets the new version only after its images are on Docker Hub, so Home Assistant
never offers a version it can't install. No hand-made version commits.

## Versions and tags

- Tags `vX.Y.Z` (stable) and `vX.Y.Z-bN` (beta), on the commit to release. The add-on version is the tag without `v`.
- A beta release is a GitHub release marked **pre-release**; a stable release is not.
- Promoting a beta to stable: create `vX.Y.Z` on `dev` right after the last `vX.Y.Z-bN`: the only commit between them
  renames the CHANGELOG heading (see CHANGELOG), so the code is the beta's. The images are rebuilt under the new tag
  (same code, new tag; no retagging of images needed). Merging `dev` into `main`
  is separate and doesn't decide what is installed: with `image:` set, the Supervisor reads only `config.yaml`,
  `CHANGELOG.md` and the README from the branch, so the merge only keeps `main`'s changelog and docs current.
- `pyproject.toml` `version`: set from the tag at build time too (or switched to a dynamic version), so package
  metadata matches the add-on (`can2mqtt` has no `--version` option today; add one if wanted).
- Version ordering needs no work: the Supervisor compares with AwesomeVersion (`0.2.13` > `0.2.13-b8`), and Python
  packaging normalises `0.2.13-b8` to `0.2.13b8`.

## Channels (option A: keep the two branches)

- `dev` stays the beta add-on repository, `main` the stable one. Installed add-ons keep their slug (`can2mqtt`), their
  config and `/addon_configs/<hash>_can2mqtt/` (the firmware directory `tools/upload.sh` in zrodlana writes to).
- The release workflow writes `version` to the channel's branch: a pre-release to `dev`, a release to `main` **and**
  to `dev` if it is higher than `dev`'s current version (beta must not offer an older version than stable, and beta
  users then get the stable build; but a stable `v0.2.13` released after `v0.2.14-b1` must not downgrade `dev`).
  Compare with `awesomeversion`, already a dependency.
- Channel-specific fields stay as they are (`description: "can2mqtt gateway - dev"` on `dev`); the workflow changes
  only the `version` line. Merging `dev` into `main` conflicts on that line every time: keep `main`'s (or drop the
  difference and name the channel in the repository's `repository.yaml` instead).

Option B, for later if others use the beta channel: one add-on repository with two add-ons (folders `can2mqtt/` and
`can2mqtt-beta/`, each with its own `config.yaml` and `slug`, same `image`), as ESPHome ships esphome / esphome-beta /
esphome-dev. Users add one URL and pick one. Costs: `config.yaml` / `Dockerfile` move into folders (or the add-on moves
to its own repository that installs can2mqtt from a tag), and switching an installed add-on to the new slug means a
reinstall with a new config directory.

## Release workflow (`publish.yml`)

Triggers: `release: types: [published]`; `workflow_dispatch` with a `tag` input as a fallback (re-run a failed publish).

Jobs:

1. **test**: checkout the tag, install with `.[dev]`, `pytest tests`. A failure stops the release.
2. **publish** (`needs: test`):
   1. checkout the **tag** (the code being released);
   2. derive `VERSION=${TAG#v}` and the channel from the tag pattern: `-bN` -> beta, else stable (this also works
      for a `workflow_dispatch` run, which has no release event). On a release event, refuse a tag whose pattern
      doesn't match `github.event.release.prerelease` (a `-bN` tag released as stable, or a plain tag as
      pre-release);
   3. write `version: "$VERSION"` into `config.yaml` and `pyproject.toml` in the checkout, not committed
      (`scripts/set-version.sh`);
   4. build and push the images (see Image build below), tagged `$VERSION`;
   5. only after a successful push: check out the channel branch(es), set the same `version` line there, commit
      `release vX.Y.Z[-bN]` and push (`permissions: contents: write`; the default `GITHUB_TOKEN` can push unless branch
      protection forbids it, then a deploy key / app token). For `dev` on a stable release, skip unless the version
      is higher than `dev`'s (see Channels). Pushes made with `GITHUB_TOKEN` don't trigger other workflows, so
      `test.yml` doesn't run on these commits (wanted).
3. One concurrency group for all releases (not one per channel: a stable release writes to `dev` too), so two
   releases can't interleave their version commits.

Failure handling: if the build fails, no version commit happens and nothing is offered; fix and re-run with
`workflow_dispatch` (`tag` input), or delete and recreate the release. If the push of the version commit fails after
the images were pushed, re-running only step 5 is safe (the images exist, the tag is immutable).

`test.yml` stays for pushes and pull requests, extended with pytest (today it only test-builds the image).

The workflow file that runs for a release is the one in the **tagged commit** (GitHub reads it from the tag's
ref), so a release needs the new `publish.yml` only in the commit it tags, i.e. on `dev`; `main` doesn't need it. For
the same reason the old `changelog.yml`, still on `main`, doesn't run for tags made on `dev`. A `workflow_dispatch`
run uses the file of the branch it is started on.

## Image build

The legacy `home-assistant/builder` action is deprecated since 2026.03 and will be removed (`@master` would then
break), so the workflows use its replacement, `home-assistant/builder/actions/build-image@2026.09.0` (Docker
BuildKit), one job per architecture on native runners (`ubuntu-24.04`, `ubuntu-24.04-arm`):

- images stay on Docker Hub under the same names, `mrkits/image-{amd64,aarch64}-can2mqtt:<version>`, so `config.yaml`
  `image:` and installed add-ons don't change. No multi-arch manifest: `image:` uses `{arch}`, which the Supervisor
  still supports;
- `cosign: false` (the legacy builder didn't sign either);
- the `io.hass.*` labels the legacy builder added are passed as `labels`, the OCI ones are in the `Dockerfile`;
- the `Dockerfile` has a default base, `ARG BUILD_FROM=ghcr.io/home-assistant/base:3.23` (multi-arch; the legacy
  builder passed `{arch}-base`); `.dockerignore` keeps venvs, tests and docs out of the build context.

## CHANGELOG

- `CHANGELOG.md` stays hand-written and the only source: entries go under `# vX.Y.Z - unreleased` with each change.
- At release time the section becomes the release notes. `scripts/release.sh X.Y.Z-bN | X.Y.Z` (on `dev`, at
  `origin/dev`, clean tree) extracts the section, shows it, asks, then tags HEAD and runs `gh release create` (with
  `--prerelease` for a beta). For a stable release it first renames the heading to `# vX.Y.Z - YYYY-MM-DD` (the
  format of the existing entries) and commits and pushes that to `dev`. The release must be created with the user's own
  `gh` login: a release created by a workflow with `GITHUB_TOKEN` doesn't trigger `publish.yml`.
- Remove `changelog.yml` (it would overwrite the hand-written file from release notes).

## Other changes

- `arch:`: drop `i386` (the new build actions support only amd64 and aarch64).
- Pin the builder actions to a release tag; update them on purpose.
- README: how to release (the script / `gh release create`), and the two add-on repository URLs.

## Migration

1. Implement on a `feature/` branch: new `publish.yml` (test + publish jobs), `test.yml` with pytest, remove
   `changelog.yml`, drop `i386`, `scripts/release.sh`. Done: `feature/releases`, to be merged into `dev` (no merge
   into `main` needed before the first release, see Release workflow).
2. First beta through the new flow: `v0.2.13-b9` (or the next number) from `dev`; check the images on Docker Hub, the
   version commit on `dev`, the update offered in Home Assistant, the install.
3. First stable: release `v0.2.13` on the last beta's commit, merge `dev` into `main` (changelog, docs); check that `main` gets the version only after the images,
   and that `dev` gets it too.
4. From then on no manual "bump ver" commits and no manual `publish.yml` runs.

## Open questions

- Branch protection on `main` / `dev`: if enabled, the workflow needs a token that may push (deploy key or GitHub App).
- Option B (one repository, two add-ons) now or later.
