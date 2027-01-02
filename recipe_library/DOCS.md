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
- **Import recipe** from a web address, a photo or screenshot, a PDF or pasted text, with a review
  step before anything is saved. See "Importing recipes with AI" below.
- **Import / export** of recipe files and whole libraries, with a preview before anything is saved.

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

## Importing recipes with AI

**Import recipe** reads a recipe from a web address, a photo or screenshot (use your phone's
camera), a PDF (including scans) or pasted text, and shows it to you in the recipe editor to check
and correct. **Nothing is saved until you press Save.**

- Web pages that publish their own recipe data are read directly. No AI and no API key is needed
  for those.
- Everything else is read by OpenAI, which needs an API key (see below). Only the source you are
  importing is sent. Your library is never sent.
- The AI is told to copy, not to improve. It may still misread things, so every import shows an
  **extraction report**: what was found, what was converted, what was unclear and what the source
  did not say. Nothing is guessed: if the source gives no serving quantity you are asked for it,
  and missing nutrition stays missing.
- Measurements are converted by the app, not the AI, and only where that is exact: kilograms to
  grams, litres to millilitres, tablespoons (15 ml) and teaspoons (5 ml) to millilitres, and
  Fahrenheit to Celsius. The original wording is kept beside the converted value. Cups, ounces,
  ranges ("2-3 tbsp"), "a handful" and the like are kept exactly as written.
- If the recipe looks like one you already have, you are shown the likely matches. Saving always
  adds a new recipe; it never replaces one.
- A document with several recipes gives you a list to import from one at a time.
- Uploaded files are kept only while you review, and deleted when you save or cancel (or after a
  day). Tick "Keep the uploaded file" on the review page to store it in the library with the recipe.

### Setting it up (administrators)

1. Open the app as a Home Assistant administrator. An **Administration** link appears in the menu.
2. Paste your **OpenAI API key**, press **Save key**, then **Test connection**.
3. Tick **AI import enabled** and save.

Every Home Assistant administrator is an administrator of this app; there is nothing to set up.
To let someone who is not a Home Assistant administrator manage the AI settings as well, open the
app's **Configuration** tab in Home Assistant, add their Home Assistant user name or user ID under
**Additional administrators**, save and restart the app.

If the **Administration** link is missing for a Home Assistant administrator, update Home Assistant:
the app learns who is an administrator from Supervisor 2026.10.4 or later. The app's log says so
when this is the reason. Naming the user under **Additional administrators** works on any version.

You can replace or remove the key, change the model, and set the largest upload, the most PDF pages
and the request timeout on the same page. Changes take effect immediately. Removing the key turns AI
import off; the rest of the app is unaffected.

### About the API key

- It is stored in the app's private data at `/data/secrets/openai_api_key`, readable only by the
  app. It is never shown again after saving (only as `sk-••••1234`), never sent to a browser, never
  written to the log, and never included in a library export or in a backup made on the Settings page.
- It **is** part of the app's data, so **a Home Assistant backup that includes this app contains the
  key**. Protect those backups, for example with backup encryption.
- It is not encrypted on the device: there is nowhere on the device to keep an encryption key that
  would be safer than the file itself.
- Use a key created just for this app, with a spending limit set in your OpenAI account. Importing
  costs money per request; the Administration page shows how many requests and tokens have been used.

## Security

- The app listens on port 8099 inside its container and serves only the Home Assistant Ingress
  proxy. It has no port mapping; do not add one and do not port-forward to it. Use your existing
  secure Home Assistant remote access.
- All household users can edit all records and import recipes. There is no per-record ownership or
  approval. Only Home Assistant administrators, and any additional administrators named in the
  app's configuration, can see or change AI settings.
- When importing from a web address the app fetches that page itself. It refuses addresses on your
  home network, on the device, or otherwise not on the public internet, including via redirects.

## Good to know

- Dietary flags and nutrition figures are household notes, not medical advice. A blank nutrition
  value means "not known", not zero.
- Recipes are archived rather than deleted. Archived recipes are hidden from lists and can be
  restored.
- A restore file is uploaded through Home Assistant, which may hold the whole upload in memory
  while passing it on. A very large library with many photos may therefore fail to upload on a
  small device.
- The AppArmor profile shipped with this version has not yet been exercised on a Home Assistant
  host. If the app will not start, or importing from the web or with AI fails with a network
  error, check the Supervisor log for AppArmor denials.
- AI import has been tested against a stand-in for the OpenAI API, not the real service. Use
  **Test connection** after adding your key; if the default model is no longer offered, it will say
  so and you can enter another.

## Updating

Refresh the Recipe Library repository in Home Assistant. When a new version is shown, select
**Update**. Home Assistant downloads the new version; nothing is built on your device.

Everything in `/data` is kept across updates and restarts: recipes, meal plans, shopping lists,
photos, import originals, backups, settings and the stored OpenAI key. Take a Home Assistant backup
before a major release. What changed in each version is on the app's Changelog tab.
