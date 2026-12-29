# Architecture and Deployment

## Runtime
FastAPI + Uvicorn on port 8099. Jinja2 + HTMX frontend. Canonical JSON under `/data/library`. Optional SQLite under `/data/cache` is disposable and rebuildable; it is never the source of truth. Backups under `/data/backups`.

## Suggested repository
```text
.github/copilot-instructions.md
docs/
schemas/
src/recipe_library/
  main.py
  config.py
  ingress.py
  models/
  repositories/
  services/
    scaling.py
    shopping.py
    validation.py
    backup.py
    import_export/
  web/routes/
  web/templates/
  web/static/
tests/
ha_app/recipe_library/
  config.yaml
  Dockerfile
  run.sh
  DOCS.md
  apparmor.txt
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
/data/backups/
```

## Home Assistant app configuration baseline
```yaml
name: Recipe Library
version: "0.1.0"
slug: recipe_library
description: Shared household recipe library
url: https://github.com/OWNER/REPOSITORY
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
```
Confirm keys against the current Home Assistant app configuration reference before release. The `data` mapping is the app's private persistent storage. Do not map Home Assistant `/config`.

## Ingress security
Listen on container port 8099. No host `ports` mapping. Reject requests unless direct peer is Supervisor proxy `172.30.32.2`. Trust `X-Remote-User-Id`, `X-Remote-User-Name`, `X-Remote-User-Display-Name` only from that peer. No separate login page. Use relative asset and navigation URLs. Read `X-Forwarded-Prefix` where supported; fall back to `X-Ingress-Path` for older supported versions, never apply both. Verify behaviour through real Ingress.

## Suggested API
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

## Write algorithm
Validate schema; check expected revision; on stale revision return 409 and preserve conflict copy; write temporary sibling file; flush/fsync where practical; atomic replace; snapshot previous revision; update manifest/index. Validate every media path resolves inside library root.

## Backups
ZIP includes canonical files, media, schemas, manifest and export timestamp. Exclude cache/temp files. Restore previews and validates everything before confirmation. Never delete current library until restore validation succeeds. Recommend an off-device backup as well.

## CI
Ruff, type checking, pytest/coverage, schema meta-validation, multi-architecture Docker build checks and dependency scanning.
