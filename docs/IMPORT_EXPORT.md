# Import / Export adapter contract

Each adapter implements detect, preview, to_canonical, from_canonical and capabilities.

Every preview reports record count, duplicates, mapped fields, unmapped fields, unit conversions/review flags, missing media, validation errors and warnings. Preserve originals in `imports/originals`. Never overwrite a possible duplicate automatically.

- Mealie: use documented import/export/API formats for a declared Mealie version; test with real fixtures.
- Paprika: support only verified documented formats or actual exports from Paprika. Preserve fields that Paprika cannot represent in canonical JSON.
- Recipe Keeper: do not invent a JSON contract. Obtain a sample export and/or current official docs before implementing each direction. Mark unsupported directions honestly.
- Canonical JSON and full-library ZIP are lossless.
- Schema.org Recipe JSON-LD is an interoperability projection and may omit household-specific metadata.
