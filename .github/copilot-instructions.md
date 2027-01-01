# Copilot instructions for Recipe Library

A FastAPI + Jinja2 + HTMX app that serves a file-based household recipe library through Home
Assistant Ingress. Read `docs/PRODUCT_SPEC.md`, `docs/ARCHITECTURE.md` and `docs/IMPORT_EXPORT.md`
before changing behaviour; they are the specification.

## Commands

```sh
pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy
pytest --cov                       # coverage must stay at or above 85%
docker build -f recipe_library/Dockerfile -t recipe-library .   # the image, as CI and releases build it
```

## Invariants that must not be broken

- **Canonical JSON files are the source of truth.** The SQLite index under `cache/` is a
  disposable cache and must always be rebuildable from the files. Never store anything only there.
- **Every write** validates against the JSON Schemas in `schema/`, then writes a temporary sibling
  file, fsyncs and atomically replaces (`repositories/files.py`). Go through `LibraryService`.
- **Recipe updates are revision-checked.** A stale `metadata.revision` raises `RevisionConflict`
  (HTTP 409) and the rejected edit is saved as a conflict copy. The replaced revision is
  snapshotted under `history/recipes/<uuid>/`.
- **Audit fields are server-owned.** Never accept `created_*`, `updated_*` or `revision` from a
  client. When there is no Ingress identity, do not attribute the change to anyone.
- **Ingress boundary** (`ingress.py`): only `172.30.32.2` is served, identity and prefix headers
  are trusted only from it, and `X-Forwarded-Prefix` takes precedence over `X-Ingress-Path`.
- **All URLs in templates are relative to `<base href>`**: write `recipes/{{ id }}`, never
  `/recipes/...`. Redirects go through `web.context.redirect`.
- **No inline scripts or styles**; the Content-Security-Policy forbids them.
- **Units**: only kg/g, l/ml, tbsp = 15 ml and tsp = 5 ml may be converted. Never convert mass to
  volume. Ambiguous amounts stay in `quantity_text` exactly as written.
- **Nutrition**: a missing value is not zero. Do not derive values (for example salt from sodium).
- **Imports never overwrite a possible duplicate** without an explicit per-record decision, and
  nothing is written before the user confirms a preview.
- **AI import never saves on its own.** Only `AiImportService.save`, reached from the review form,
  writes a recipe. AI output is untrusted: validate it against the intermediate schema, then map it
  with deterministic code. Never let the AI do arithmetic or fill gaps; missing stays missing.
- **The OpenAI API key** lives only in `<data>/secrets/openai_api_key`. Never return, log, export,
  template or test-fixture a real key, and never add an environment variable or build argument for it.
- **Administrative routes** use `require_admin` and `check_csrf` from `web/authz.py`.
- **Server-side fetches of user-supplied URLs** go through `UrlFetcher`, which blocks non-public addresses.
- **Do not invent third-party formats.** An adapter needs documented formats or real export
  fixtures; otherwise mark the direction unsupported in its `Capabilities`.

## Conventions

- Records are plain `dict[str, Any]` validated by JSON Schema; enumerations shown in the UI are
  read from the schemas (`SchemaRegistry.choices`), not duplicated in code.
- Domain errors live in `errors.py`; `web/errors.py` maps them to HTTP responses.
- In Jinja, use `record["items"]` and `recipe["yield"]`: `.items` would resolve to the dict method.
- **Versions and releases.** Merging to `master` releases automatically (`docs/RELEASING.md`). Do
  not bump versions by hand for an ordinary change: the release workflow writes `__version__`, the
  changelog section and `version` in `recipe_library/config.yaml`. Put `#minor` or `#major` in a
  commit message (or pull request title) to ask for more than a patch. To write release notes
  yourself, add them under `## Unreleased` at the top of `recipe_library/CHANGELOG.md`. Never edit
  `version` in `recipe_library/config.yaml`. Do not write `#minor` or `#major` in a commit message
  for any other reason.
- `recipe_library/` at the repository root is the Home Assistant app folder, not Python code; the
  Python package is `src/recipe_library/`. Keep exactly one `config.yaml` in the repository.
- All state lives under `/data`. Start-up must not modify stored files (`tests/test_persistence.py`).
- Tests use `fastapi.testclient.TestClient` with the Supervisor proxy address as the peer; see
  `tests/conftest.py`. AI tests use `FakeProvider` or a fake HTTP transport (`tests/ai_helpers.py`);
  no test may call the real OpenAI API.
