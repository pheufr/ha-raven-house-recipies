# Architecture and Deployment

## Runtime
FastAPI + Uvicorn on port 8099. Jinja2 + HTMX frontend. Canonical JSON under `/data/library`. Optional SQLite under `/data/cache` is disposable and rebuildable; it is never the source of truth. Backups under `/data/backups`.

## Repository
```text
.github/copilot-instructions.md
.github/workflows/          ci.yml, release.yml
docs/
schema/                     JSON Schemas (bundled into the package as recipe_library/schemas)
src/recipe_library/
  main.py
  config.py
  ingress.py
  errors.py
  models/
  repositories/             files.py, library.py, recipes.py, documents.py, search_index.py
  services/
    scaling.py
    shopping.py
    validation.py
    library.py
    health.py
    backup.py
    import_export/
    ai_import/              see docs/AI_IMPORT.md
  web/routes/               api.py, pages.py
  web/templates/
  web/static/
tests/
repository.yaml             makes the repository a Home Assistant app repository
recipe_library/             the Home Assistant app
  config.yaml               carries `image:` and the latest published `version`
  Dockerfile                builds from the repository root; used by CI and releases
  run.sh
  DOCS.md
  CHANGELOG.md
  translations/
  apparmor.txt
scripts/ha_release.py       release rules: what to release and as which version, published-image check
scripts/package_ha_app.py   development only: a folder Home Assistant can build locally
requirements-build.txt      hash-locked build tools for the image's build stage
requirements.txt            hash-locked runtime dependencies for the app image
pyproject.toml
README.md
```

## Runtime data
```text
/data/library/
  library.json
  recipes/{mains,sides,desserts,baking,other}/
  ingredients/
  plans/meal-plans/
  plans/shopping-lists/
  media/
  imports/originals/
  history/recipes/<uuid>/<revision>.json
/data/cache/search-index.sqlite
/data/cache/ai-imports/<job>/      sources and drafts awaiting review; deleted after import
/data/backups/
/data/settings/ai.json             non-secret AI settings
/data/settings/ai-usage.json       usage totals and recent import events
/data/secrets/openai_api_key       mode 0600; never exported, logged or returned
/data/options.json                 written by Supervisor from the app configuration (admin_users)
```

## Home Assistant app configuration baseline
```yaml
name: Recipe Library
version: "0.1.0"
slug: recipe_library
description: Shared household recipe library
url: https://github.com/pheufr/ha-raven-house-recipies
arch:
  - aarch64
  - amd64
init: false
startup: application
boot: auto
ingress: true
ingress_port: 8099
panel_icon: mdi:book-open-page-variant
panel_title: Recipe Library
panel_admin: false
map:
  - type: data
    read_only: false
options:
  admin_users: []
schema:
  admin_users:
    - str
```
Home Assistant administrators may manage the AI integration; `admin_users` names any other users who may as well. Only Home Assistant administrators can edit app configuration. How administrators are recognised is described in `docs/AI_IMPORT.md`.

The app makes outbound connections only for recipe import: to web pages a user asks to import, and to the OpenAI API when an administrator has configured it.
These keys were checked against the Home Assistant app configuration reference in December 2026; confirm them again before each release. The `data` mapping is the app's private persistent storage. Do not map Home Assistant `/config`.

Since Supervisor 2026.04 the `BUILD_FROM` build argument is no longer supplied, so the Dockerfile names and pins its base image (`ghcr.io/home-assistant/base-python`, published for aarch64 and amd64).

## Ingress security
Listen on container port 8099. No host `ports` mapping. Reject requests unless direct peer is Supervisor proxy `172.30.32.2`. The one exception is `GET /health` from the container's own loopback address, which the image health check uses. Trust `X-Remote-User-Id`, `X-Remote-User-Name`, `X-Remote-User-Display-Name` only from that peer. No separate login page. Use relative asset and navigation URLs. Read `X-Forwarded-Prefix` where supported; fall back to `X-Ingress-Path` for older supported versions, never apply both. Verify behaviour through real Ingress.

## API
GET /health
GET /api/me
GET/POST /api/recipes
GET/PUT /api/recipes/{uuid}
POST /api/recipes/{uuid}/archive
POST /api/recipes/{uuid}/restore
POST /api/recipes/{uuid}/scale-preview
GET/POST /api/plans
PUT /api/plans/{uuid}
GET/POST /api/shopping-lists
PUT /api/shopping-lists/{uuid}
POST /api/shopping-lists/from-plan
POST /api/import/preview
POST /api/import/commit
GET /api/export/recipe/{uuid}
GET /api/export/library.zip
GET /api/settings/health

Added while building, because the screens in the product specification need them:
POST /api/recipes/{uuid}/image
GET/DELETE /api/plans/{uuid}
GET/DELETE /api/shopping-lists/{uuid}
POST /api/shopping-lists/{uuid}/regenerate
GET /api/import/formats
POST /api/settings/reindex
GET/POST /api/backups
GET/DELETE /api/backups/{name}
POST /api/restore/preview
POST /api/restore/commit

AI-assisted import (docs/AI_IMPORT.md):
GET /api/ai-import/status
POST /api/ai-import/jobs
GET/DELETE /api/ai-import/jobs/{id}
POST /api/ai-import/jobs/{id}/recipes/{n}/save
GET/PUT /api/admin/ai                administrators only
PUT/DELETE /api/admin/ai/key         administrators only
POST /api/admin/ai/test              administrators only

## Write algorithm
Validate schema; check expected revision; on stale revision return 409 and preserve conflict copy; write temporary sibling file; flush/fsync where practical; atomic replace; snapshot previous revision; update manifest/index. Validate every media path resolves inside library root.

The expected revision of a recipe is the `metadata.revision` sent with the update. Conflict copies are kept under `history/recipes/<uuid>/conflicts/`. Meal plans and shopping lists have no revision field in their schemas; for those, `metadata.updated_at` is the concurrency token.

The recipe files are the index of record: on every listing the app compares file sizes and modification times with the SQLite cache, re-reads what changed, and rewrites `library.json` if the set of recipes differs. Files edited or added outside the app are therefore picked up without a restart.

## Backups
ZIP includes canonical files, media, schemas, manifest and export timestamp. Exclude cache/temp files. Restore previews and validates everything before confirmation. Never delete current library until restore validation succeeds. Recommend an off-device backup as well.

## CI
Ruff, type checking, pytest/coverage, schema meta-validation, Home Assistant app configuration and release-rule checks, dependency scanning, and for each architecture a build of the image, a run of the container, and a check that data survives replacing it.

## Deployment
Home Assistant installs the app from this repository and pulls a pre-built multi-architecture image, `ghcr.io/pheufr/recipe-library:<version>`. Every push to the default branch that changes the app is released automatically: the release workflow chooses the version, publishes that image, and only afterwards commits the version into `recipe_library/config.yaml`, tags it and creates the GitHub release; see `docs/RELEASING.md`. The app keeps all state under `/data` and changes no stored file at start-up, so replacing the container is all an update does.
