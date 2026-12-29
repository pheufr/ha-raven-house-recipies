# Recipe Library — Product Specification v1.0

## Purpose
A shared household recipe library, accessed through Home Assistant Ingress. All household members can edit shared recipes. The canonical data is a portable file library, not a vendor-specific database.

## Records
### Recipe
Permanent UUID, name, description, status, categories, tags, cuisine/course, yield, timing, ingredient groups, instruction sections, notes, nutrition, dietary metadata, media, source attribution and audit metadata.

### Ingredient
Structured fields: optional canonical ingredient UUID, name, numeric quantity if known, unit, quantity_text for ambiguous amounts, preparation, size, optionality, substitutions and notes.

Metric conventions: g, kg, ml, l, °C; countable `each`; culinary `tsp`, `tbsp`; qualitative `pinch`, `to_taste`. Conversions allowed: kg↔g, l↔ml, tbsp=15ml, tsp=5ml. Do not convert mass to volume without ingredient-specific density. Preserve cups, handfuls, ranges and “to taste” as text if ambiguous.

### Instructions
Ordered sections and ordered steps. Steps may contain timer_seconds, temperature_c, equipment, ingredient references, image and tip.

### Nutrition
Optional; basis must be per_serving, per_100g or whole_recipe. Fields: energy_kcal, protein_g, carbohydrate_g, sugars_g, fat_g, saturates_g, fibre_g, salt_g. Values require source/provenance where known. Missing is not zero.

### Meal plans
Separate JSON records with UUID and dated entries. Each entry references recipe UUID, meal slot (breakfast/lunch/dinner/snack/other) and planned servings. Do not duplicate recipe content into plans.

### Shopping lists
Separate JSON records with UUID and items. Generated from meal plans by scaling ingredients to planned servings. Aggregate only when canonical ingredient identity and units are compatible. Do not merge unlike units blindly. Lists are snapshots and require explicit regeneration after recipe changes.

## Screens
- Home: search, recently updated, shortcuts.
- Recipe index: search by name/ingredient/description; filter category, tag, course, dietary flags; sort by name, updated, prep time or total time.
- Recipe detail: photo, description, source, yield, timing, scalable ingredients, instructions, cooking mode, notes and nutrition.
- Recipe editor: add/remove/reorder ingredient groups and steps; structured quantities; preserve textual quantities; revision-aware save.
- Cooking mode: one step at a time, next/previous, timer controls and temperature display.
- Meal planner: week/list view, date navigation, meal slots, recipe and servings.
- Shopping list: create from selected meal plan, edit, check off, add/remove items.
- Import/export: preview, validation, duplicate detection, conversions, unsupported-field report, commit only after confirmation.
- Settings: library health, missing media, duplicate UUIDs, backup/export.

## Shared editing
All household users can edit shared records. Attribute edits from trusted Home Assistant Ingress user identity headers. No per-record ownership or approval workflow in v1. Missing identity must not be attributed to a fabricated user.

## Non-goals
No public social network, grocery ordering, medical dietary advice, multi-household tenancy, real-time collaborative text editing or cloud database.
