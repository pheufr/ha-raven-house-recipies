# Import / Export adapter contract

Each adapter implements detect, preview, to_canonical, from_canonical and capabilities.

Every preview reports record count, duplicates, mapped fields, unmapped fields, unit conversions/review flags, missing media, validation errors and warnings. Preserve originals in `imports/originals`. Never overwrite a possible duplicate automatically.

- Mealie: use documented import/export/API formats for a declared Mealie version; test with real fixtures.
- Paprika: support only verified documented formats or actual exports from Paprika. Preserve fields that Paprika cannot represent in canonical JSON.
- Recipe Keeper: do not invent a JSON contract. Obtain a sample export and/or current official docs before implementing each direction. Mark unsupported directions honestly.
- Canonical JSON and full-library ZIP are lossless.
- Schema.org Recipe JSON-LD is an interoperability projection and may omit household-specific metadata.

## Adapter status

| Adapter | Import | Export | Basis |
| --- | --- | --- | --- |
| `canonical` | Yes | Yes | The app's own schemas. Recipe JSON, list of recipes, single-recipe ZIP, library ZIP (recipes and media; plans and lists come back through Restore). |
| `schema-org` | Yes | Yes | The vocabulary published at schema.org. Reads `.json`/`.jsonld` and JSON-LD embedded in a saved web page. |
| `mealie` | Yes | No | The `RecipeOut` model in the Mealie 3.33.0 source: camelCase API JSON and the snake_case JSON in a bulk-export ZIP. **Tested only with hand-built fixtures, not real exports**; every preview says so. |
| `paprika` | No | No | No verified format and no real export. `.paprikarecipes` files are recognised and refused. |
| `recipe-keeper` | No | No | No documented contract. |

To promote an adapter, add real export files under `tests/fixtures/`, extend the tests to cover
them, and only then change its `Capabilities`.

Decisions offered for each record in a preview: `import` (as a new recipe; a fresh UUID is assigned
if the id is taken), `replace` (only when the UUID matches an existing recipe; goes through the
normal revisioned write, so the old revision is kept), or `skip`. A possible duplicate defaults to
`skip`. Duplicates are detected by UUID, by source record id, by source URL and by name.
