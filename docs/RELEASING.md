# Releasing

Releases are automatic. Merge to `master` and GitHub Actions does the rest: it tests the commit,
chooses the version, builds the image for `aarch64` and `amd64`, publishes it to GHCR, and only
then tells Home Assistant about the new version, tags it and creates the GitHub release. Nobody
builds, packages, tags or copies anything by hand.

The workflow follows the one in `pheufr/ha-raven-house-cards` (version, tag and release notes on
every push to the default branch), with the image published and checked before the version is.

## What is released, and as which version

Every push to `master` runs the **Release** workflow, which first runs all of CI on the commit.

- **Is there anything to release?** Only if a commit since the last release changes the app: `src/`,
  `schema/`, `recipe_library/` (except its changelog), `pyproject.toml`, the `requirements*.txt`
  lock files or `.dockerignore`. Documentation, tests, scripts and workflow changes are checked but
  not released. The list is `RELEASE_PATHS` in `scripts/ha_release.py`.
- **Which version?**
  - If a commit raised `__version__` in `src/recipe_library/__init__.py` above the last release,
    that version is used as it is.
  - Otherwise the last release is stepped: a **patch** by default, a **minor** step if any commit
    message since the last release contains `#minor`, a **major** step if one contains `#major`.
    With merge commits the pull request title is part of the message, so putting `#minor` in the
    title is enough.
- **What do the notes say?** The `## Unreleased` section of `recipe_library/CHANGELOG.md` if you
  wrote one (it is renamed to the version), or a `## X.Y.Z` section if you wrote that. Otherwise
  the subjects of the commits being released. Home Assistant shows this changelog to users.

To choose the size of the step yourself, run the workflow by hand from the Actions tab (**Run
workflow**, on `master`) and pick `patch`, `minor` or `major`. That releases what has been merged
since the last release; if nothing in the app has changed, it does nothing.

## How a version reaches users

| Where | What it means | Who changes it |
| --- | --- | --- |
| `ghcr.io/pheufr/recipe-library:X.Y.Z` | The image for that version. Never replaced. | The release workflow. |
| `recipe_library/config.yaml` `version` | The version Home Assistant offers. | **Only** the release workflow, after the image is verified. |
| `src/recipe_library/__init__.py` `__version__` | The version of the source. | The release workflow; a developer only to choose a version deliberately. |
| Git tag `vX.Y.Z` and GitHub release | The source the image was built from, plus the version. | The release workflow, last. |

Home Assistant installs the image whose tag equals `version` in `config.yaml`. Because the workflow
commits that line only after the image has been published and checked, the two cannot drift apart
and users are never offered a version that has no image. `version: "0.0.0"` means nothing has been
published yet.

The workflow (`.github/workflows/release.yml`), with the rules in `scripts/ha_release.py`:

1. decides whether to release and as which version (`plan`);
2. runs all of CI on the commit: lint, type checks, tests, schema and app-configuration checks,
   dependency audit, and a build-and-run of the image for each architecture;
3. settles the version against GHCR (`resolve`): a version whose image this commit already built is
   finished rather than rebuilt; a version whose image another commit built is skipped;
4. writes the version and its changelog section into the source being built (`stamp`);
5. builds both architectures in one step and pushes one multi-architecture manifest under the
   version tag, so the tag appears only if both builds succeed;
6. reads the image back from GHCR **without credentials**, as Home Assistant will, and checks that
   both architectures are present, labelled with this version and built from this commit;
7. commits `chore(release): vX.Y.Z [skip ci]` to `master`: `__version__`, the changelog section and
   `version: "X.Y.Z"` in `recipe_library/config.yaml`. This is the moment users are offered it;
8. tags that commit `vX.Y.Z` and creates the GitHub release from the changelog section plus
   GitHub's generated notes.

If any step before 7 fails, `config.yaml` is untouched and users see nothing new. Fix the cause and
re-run the failed job, or just push the fix: either finishes the release. Re-running never rebuilds
or replaces an image that is already published. If a published image turns out to be wrong, push a
fix and let the next version replace it; do not move a tag.

Things worth knowing:

- **One release at a time.** Releases queue. If several pushes arrive while one is building, the
  next release contains all of them.
- **A push that lands during a release is not lost.** The release commit is then made on top of it,
  and the tag stays on the commit the image was built from, so that push is released next. (In that
  one case the tagged commit sits beside `master` rather than on it.)
- **The release commit does not start another release**: it is pushed with the workflow's own token.
- **Do not write `#minor` or `#major` in a commit message unless you mean it.**
- No `latest` tag is published: Home Assistant must never be able to pick up an image by anything
  other than its version.
- CI for pull requests is `.github/workflows/ci.yml`. It does not also run on pushes to `master`,
  because the release workflow calls it there.

## One-time GitHub setup

These cannot be done from the repository and have to be done once by the owner.

1. **Let the first release run.** Merging the pull request that introduced this workflow starts
   it. It will push the image and then stop at "Image is complete and anyone can pull it", because
   a new GHCR package starts out private.
2. **Make the package public.** GitHub → your profile → Packages → `recipe-library` → Package
   settings → Change visibility → Public. On the same page, check that the package is linked to
   this repository and that the repository has Write access under "Manage Actions access".
3. **Re-run the failed job.** It finds the image already published, verifies it anonymously,
   commits the version, tags it and creates the release.
4. **Make the repository public** (Settings → General → Danger Zone → Change visibility), so Home
   Assistant can read the app repository without credentials. Do this after step 3, so nobody can
   add the repository while it still offers version 0.0.0.
5. **If the default branch is protected**, allow GitHub Actions to push to it (or add
   `github-actions[bot]` to the bypass list). Step 7 of the workflow pushes the release commit; with
   a protection rule that blocks it, the job fails with a message saying so.
6. **Workflow approval.** Runs started by an automation account (for example a merge made by a
   coding agent) may wait for "Approve and run" in the Actions tab. A merge you make yourself runs
   straight away.

Nothing else is needed: the workflow uses the built-in `GITHUB_TOKEN` (`packages: write`,
`contents: write` for the publish job only), and there are no stored registry credentials.

## Rolling back

Home Assistant offers whatever `config.yaml` says. To withdraw a bad release, publish a new version
with the fix. A user who has already updated can restore the app from the Home Assistant backup
taken before updating; their library is also exportable from the app's Settings page at any time.

## User data and future migrations

Everything the app stores is under `/data` (library, media, import originals, backups, settings,
secrets, cache). Nothing is written to the image's own filesystem, and starting the app changes no
existing file: it only creates folders and a manifest that are missing, and rebuilds the search
index, which is a cache. A test (`tests/test_persistence.py`) and a CI step hold this in place.

Records carry `schema_version` (currently `1.0.0`) and there are no migrations yet. When one is
needed, it must:

- be explicit and versioned (run once per library, recorded in the manifest), never on every start;
- back up what it is about to change, using the existing backup service, before changing it;
- be safe to run again after an interruption;
- keep every field and file it does not understand;
- come with a documented way back (restore the backup with the previous version of the app).

## Development builds

Build and run the image locally, exactly as the workflow does:

```sh
docker build -f recipe_library/Dockerfile -t recipe-library .
docker run --rm -e RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS=1 -p 127.0.0.1:8099:8099 recipe-library
```

To try unreleased code on a Home Assistant instance, `python scripts/package_ha_app.py` writes
`dist/recipe_library/`, a self-contained folder without an `image:` line that Home Assistant builds
itself when copied to `local_apps/recipe_library/`. This is for development and debugging only. It
is generated from the same files as the published app and is never the source of a release.
