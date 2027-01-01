# Test fixtures

Everything here was written by hand for these tests. None of it is an export from a real application.

| File | What it is |
| --- | --- |
| `schema_org_recipe.jsonld` | A Schema.org `Recipe` inside an `@graph`, using the vocabulary published at <https://schema.org/Recipe>. |
| `mealie_recipe_api.json` | A recipe shaped like Mealie 3.33.0's `RecipeOut` model as returned by `GET /api/recipes/{slug}` (camelCase keys). Built from the published model, **not** captured from a running Mealie. |

`docs/IMPORT_EXPORT.md` asks for third-party adapters to be tested with real fixtures. Until real
exports are added here, the Mealie adapter stays marked as unverified in its capabilities and in
every import preview, and Paprika and Recipe Keeper stay unsupported.
