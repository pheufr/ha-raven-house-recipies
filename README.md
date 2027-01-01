# Recipe Library

A shared, file-based household recipe library packaged as a Home Assistant OS app for Home
Assistant Green. Everyone in the household opens it through Home Assistant Ingress and can read
and edit the same recipes, meal plans and shopping lists. The library itself is a folder of plain
JSON files and photos, not a database.

This repository started as a design brief (the documents in [`docs/`](docs/) and the schemas in
[`schema/`](schema/)). It now contains the application built to that brief.

## What is in it

- **Recipes**: structured metric ingredients, ordered steps with timers and temperatures, photos,
  notes, nutrition, dietary flags, source attribution. Search, filter and sort.
- **Scaling** that multiplies numbers and leaves written amounts ("a handful", "2 cups") alone.
- **Cooking mode**: one step at a time with timers.
- **Revision-aware saving**: a stale edit gets a 409, is kept as a conflict copy and never
  overwrites someone else's work. Every replaced revision is snapshotted.
- **Meal planner** and **shopping lists** generated from a plan, adding quantities up only when
  the ingredient and units are compatible.
- **AI-assisted import** from a web address, photo, PDF or pasted text: extracted by OpenAI (or read
  straight from a page's own recipe data), normalised by deterministic code, reviewed and corrected
  in the editor, and saved only on approval. Optional; see [`docs/AI_IMPORT.md`](docs/AI_IMPORT.md).
- **Import / export** with a preview step, duplicate detection and honest per-format capabilities.
- **Backup and restore** of the whole library as a ZIP, validated in full before anything is replaced.
- **Ingress security**: only the Supervisor proxy (`172.30.32.2`) is served; user identity is
  taken only from its headers; all URLs are relative.

User-facing documentation is in [`recipe_library/DOCS.md`](recipe_library/DOCS.md).

## Install on Home Assistant

This repository is a Home Assistant app repository. In Home Assistant open **Settings → Apps**, add
the repository by its address, refresh, and install **Recipe Library**:

```text
https://github.com/pheufr/ha-raven-house-recipies
```

Home Assistant downloads a pre-built image; nothing is built on the device. To update, refresh the
repository and choose **Update**. Details and the verification status are in
[`docs/INSTALL_HOME_ASSISTANT.md`](docs/INSTALL_HOME_ASSISTANT.md).

## Releases

Releases are automatic. Every push to `master` that changes the app makes GitHub Actions test the
commit, choose the next version, build the `aarch64` and `amd64` image, publish it to
`ghcr.io/pheufr/recipe-library`, and only then offer the version to Home Assistant, tag it and
create the GitHub release. The version goes up by a patch unless a commit message contains `#minor`
or `#major`, or the pull request raised `__version__` itself. See
[`docs/RELEASING.md`](docs/RELEASING.md), including the one-time GitHub setup.

## Develop

Requires Python 3.12 or newer.

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

ruff check . && ruff format --check .
mypy
pytest --cov
```

Run it locally, outside Home Assistant:

```sh
RECIPE_LIBRARY_DATA_DIR=.dev-data \
RECIPE_LIBRARY_HOST=127.0.0.1 \
RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS=1 \
python -m recipe_library
# open http://127.0.0.1:8099/
```

`RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS` is for development only. It lets any peer connect, and it
never makes identity or prefix headers trusted, so edits made this way are saved without a name.

| Variable | Default | Meaning |
| --- | --- | --- |
| `RECIPE_LIBRARY_DATA_DIR` | `/data` | Holds `library/`, `cache/` and `backups/`. |
| `RECIPE_LIBRARY_HOST` / `RECIPE_LIBRARY_PORT` | `0.0.0.0` / `8099` | Listen address. |
| `RECIPE_LIBRARY_TRUSTED_PROXIES` | `172.30.32.2` | Comma-separated peers that are served and whose headers are trusted. |
| `RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS` | off | Development only, see above. |
| `RECIPE_LIBRARY_SCHEMA_DIR` | bundled | Where the JSON Schemas are read from. |
| `RECIPE_LIBRARY_ADMIN_USERS` | none | Comma-separated user ids or names who are app administrators, in addition to Home Assistant administrators and `admin_users` in the Home Assistant app configuration. Outside Home Assistant this is the only way to be one. |
| `RECIPE_LIBRARY_OPENAI_BASE_URL` | `https://api.openai.com/v1` | For pointing AI import at a stand-in server in development. |

There is deliberately no environment variable for the OpenAI API key. It is entered in the app's
Administration page and stored in `<data dir>/secrets/`, never in the repository, the image or CI.

## Layout

```text
docs/                     product spec, architecture, import/export contract, install notes
schema/                   JSON Schemas for recipes, meal plans, shopping lists and the manifest
src/recipe_library/
  main.py  config.py  ingress.py  errors.py
  models/                 request and query models
  repositories/           atomic file storage, manifest, SQLite search index (a disposable cache)
  services/               validation, scaling, shopping, library, health, backup, import_export/
  services/ai_import/     provider interface, OpenAI provider, prompts, extraction, normalisation,
                          mapping, provenance, duplicates, safe URL fetcher, settings and key store
  web/                    routes (api.py, pages.py), Jinja2 templates, static assets (HTMX vendored)
tests/
repository.yaml           makes this repository a Home Assistant app repository
recipe_library/           the Home Assistant app: config.yaml (with the published image and version),
                          Dockerfile, run.sh, DOCS.md, CHANGELOG.md, apparmor.txt, translations/
scripts/ha_release.py     release rules used by the release workflow
scripts/package_ha_app.py development only: a folder Home Assistant can build locally
requirements.txt          hash-locked runtime dependencies used by the app image
requirements-build.txt    hash-locked build tools used by the image's build stage
.github/workflows/        ci.yml (checks, both image builds) and release.yml (publish)
```

Build and run the image locally, exactly as a release does:

```sh
docker build -f recipe_library/Dockerfile -t recipe-library .
docker run --rm -e RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS=1 -p 127.0.0.1:8099:8099 recipe-library
```

Local builds and `scripts/package_ha_app.py` are for development and debugging. Published images
come only from GitHub Actions.

Regenerate the lock file after changing dependencies in `pyproject.toml` (add `--upgrade` to
move every pin to the newest release):

```sh
uv pip compile pyproject.toml --universal --generate-hashes --python-version 3.13 -o requirements.txt
```

## API

JSON API under `/api` (OpenAPI document at `/api/openapi.json`); `GET /health` for liveness.

| Area | Endpoints |
| --- | --- |
| Identity | `GET /api/me` |
| Recipes | `GET/POST /api/recipes`, `GET/PUT /api/recipes/{id}`, `POST …/archive`, `POST …/restore`, `POST …/scale-preview`, `POST …/image` |
| Meal plans | `GET/POST /api/plans`, `GET/PUT/DELETE /api/plans/{id}` |
| Shopping lists | `GET/POST /api/shopping-lists`, `GET/PUT/DELETE /api/shopping-lists/{id}`, `POST /api/shopping-lists/from-plan`, `POST …/{id}/regenerate` |
| AI import | `GET /api/ai-import/status`, `POST /api/ai-import/jobs`, `GET/DELETE /api/ai-import/jobs/{id}`, `POST /api/ai-import/jobs/{id}/recipes/{n}/save` |
| AI administration (administrators only) | `GET/PUT /api/admin/ai`, `PUT/DELETE /api/admin/ai/key`, `POST /api/admin/ai/test` |
| Import / export | `GET /api/import/formats`, `POST /api/import/preview`, `POST /api/import/commit`, `GET /api/export/recipe/{id}?format=canonical\|zip\|schema-org`, `GET /api/export/library.zip` |
| Settings | `GET /api/settings/health`, `POST /api/settings/reindex`, `GET/POST /api/backups`, `GET/DELETE /api/backups/{name}`, `POST /api/restore/preview`, `POST /api/restore/commit` |

`PUT /api/recipes/{id}` must carry the `metadata.revision` the edit was based on. Plans and
shopping lists use `metadata.updated_at` the same way.

## Import and export formats

| Format | Import | Export | Status |
| --- | --- | --- | --- |
| Canonical JSON, recipe ZIP, library ZIP | Yes | Yes | Lossless. |
| Schema.org Recipe JSON-LD | Yes | Yes | Interoperability projection; omits household metadata. |
| Mealie 3.33.0 recipe JSON / bulk-export ZIP | Yes | No | Written from Mealie's published recipe model. **Not verified against a real export**; tested only with hand-built fixtures. |
| Paprika | No | No | Refused: no verified format or real export available. |
| Recipe Keeper | No | No | Refused: no documented contract. |

## Decisions and known gaps

Where the brief left something open, or could not be satisfied, this is what was done:

- **`.github/copilot-instructions.md` and the milestone list** referred to by the original README
  were not in the repository. The whole specification was implemented in one pass, and a
  `copilot-instructions.md` describing the project as built was added.
- **Schemas stay in `schema/`**, where they were committed, rather than `schemas/` as the
  architecture document suggests. They are bundled into the Python package at build time.
- **Ingredient `notes`** is listed in the product spec but was missing from the recipe schema
  (which forbids unknown ingredient fields). An optional `notes` string was added to the schema.
- **Shopping list identity.** The spec says to aggregate on canonical ingredient identity. Most
  recipes have no `ingredient_id`, so ingredients without one are matched on their exact name and
  size instead (ignoring case). An ingredient with an id is never merged with one without.
- **Planned servings** are interpreted in the recipe's own yield unit: 2 planned "servings" of a
  recipe that yields 1 loaf means 2 loaves.
- **Delete** exists for meal plans, shopping lists and device backups. Recipes can only be archived.
- **Canonical ingredient records** (`ingredients/`) have no schema in the brief, so the folder is
  created but the app does not manage its contents.
- **Third-party adapters** need real export files to be trusted. See the table above and
  [`tests/fixtures/README.md`](tests/fixtures/README.md).
- **AI import is not verified against the real OpenAI API**, only against stand-ins that follow its
  published specification. Decisions specific to that feature are listed in `docs/AI_IMPORT.md`.
- **Home Assistant administrators are the app's administrators.** Supervisor reports the user's
  groups through Ingress. The app believes that only under Supervisor 2026.10.4 or later, because
  earlier versions would pass on a value forged by the browser. Other users can be named in the
  app's configuration.
- **Releases are automatic and cumulative.** A push that changes nothing in the app (documentation,
  tests, workflows) is checked but not released.
- **The published version lives in `recipe_library/config.yaml` and is written only by the release
  workflow**, after the image is on GHCR and pullable without credentials. That is what stops Home
  Assistant offering a version whose image does not exist.
- **Not verified on real hardware.** CI builds the image for amd64 and (under emulation) aarch64 and
  runs it. It has not been installed on a Home Assistant Green or run through real Ingress, and the
  AppArmor profile is untested there. The release workflow itself has not yet published a release.
- **No licence file** was part of the brief, so none was added.

Third-party code: [htmx](https://htmx.org) 2.0.11 (Zero-Clause BSD) is vendored in
`src/recipe_library/web/static/vendor/` so the app works offline.
