# Recipe Library

A shared recipe library for your household. Everyone who can open Home Assistant can read and
edit the recipes, plan meals and build shopping lists.

## Opening it

Start the app and choose **Open Web UI**, or turn on **Show in sidebar**. There is no separate
login: the app is only reachable through Home Assistant, and it uses your Home Assistant user to
record who changed what.

## What it does

- **Recipes** with structured, metric ingredients, steps with timers and temperatures, photos,
  notes, nutrition and source details. Search by name, ingredient or description; filter by
  category, tag, course and dietary flags.
- **Scaling**: numbers are multiplied; amounts written in words ("a handful", "2 cups") are
  shown as written and flagged, never guessed.
- **Cooking mode**: one step at a time with timers.
- **Meal planner** by week, and **shopping lists** generated from a plan. Quantities are added up
  only when the ingredient and unit are compatible (g with kg, ml with l and spoons).
  A list is a snapshot: regenerate it if recipes or the plan change.
- **Import / export** with a preview before anything is saved.

## If two people edit the same recipe

The second save is not allowed to overwrite the first. You are told who saved in between, your
version is kept as a file under `history/recipes/<id>/conflicts/`, and you can review the current
version before saving again. Every saved revision is also kept under `history/recipes/<id>/`.

## Where your data lives

Everything is in the app's private storage (`/data`), which Supervisor keeps across restarts and
updates and includes in Home Assistant backups:

| Folder | Contents |
| --- | --- |
| `/data/library` | The recipes, plans, lists and photos as plain JSON and image files. This is the library. |
| `/data/backups` | ZIP backups made from the Settings page. |
| `/data/cache` | A search index and temporary files. Safe to delete; it is rebuilt. |

The app does not use, and cannot see, your Home Assistant configuration folder.

## Backups

**Settings → Create backup now** writes a ZIP of the whole library to `/data/backups`.
**Download the whole library** gives you the same ZIP to keep somewhere else. Please do keep a copy
off this device as well as your normal Home Assistant backups.

**Restore** checks the whole file first and shows what it contains. Only after you confirm is the
library replaced, and a backup of the library as it was is made first.

## Import and export formats

| Format | Import | Export | Notes |
| --- | --- | --- | --- |
| Recipe Library JSON / ZIP | Yes | Yes | Lossless. |
| Schema.org Recipe (JSON-LD) | Yes | Yes | Widely understood, but leaves out household details. |
| Mealie 3.33.0 recipe JSON / export ZIP | Yes | No | Follows Mealie's published format; **not yet tested with real Mealie exports**, so check the preview. |
| Paprika | No | No | No verified format to build against yet. |
| Recipe Keeper | No | No | No documented format. |

Possible duplicates are never imported or overwritten unless you choose that for the recipe in
question. The file you imported is kept under `imports/originals` in the library.

## Security

- The app listens on port 8099 inside its container and serves only the Home Assistant Ingress
  proxy. It has no port mapping; do not add one and do not port-forward to it. Use your existing
  secure Home Assistant remote access.
- All household users can edit all records. There is no per-record ownership or approval.

## Good to know

- Dietary flags and nutrition figures are household notes, not medical advice. A blank nutrition
  value means "not known", not zero.
- Recipes are archived rather than deleted. Archived recipes are hidden from lists and can be
  restored.
- A restore file is uploaded through Home Assistant, which may hold the whole upload in memory
  while passing it on. A very large library with many photos may therefore fail to upload on a
  small device.
- The AppArmor profile shipped with this version has not yet been exercised on a Home Assistant
  host. If the app will not start, check the Supervisor log for AppArmor denials.

## Updating

A locally installed app does not update itself. To update, build a new package from the source
repository (`python scripts/package_ha_app.py`), replace the contents of
`local_apps/recipe_library/` with it, then reload the app store in Home Assistant so it notices
the new version and update (or rebuild) the app from its page. Your data in `/data` is kept.
