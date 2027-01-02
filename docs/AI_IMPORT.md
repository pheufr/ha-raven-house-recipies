# AI-assisted recipe import

How the feature is built. User-facing documentation is in `recipe_library/DOCS.md`.

## Pipeline

```text
source ──► extraction ──► intermediate ──► normalisation ──► canonical draft ──► review ──► library
(url/file/   (Stage 1)      (as written)      + mapping          + provenance       (person)
 text)                                        (Stage 2)          + duplicates
```

1. **Source handling** (`services/ai_import/extraction.py`). Input is validated (type by magic
   bytes, size, PDF page count) and stored in the disposable cache under `cache/ai-imports/<job>/`.
2. **Stage 1, extraction.** A web page's Schema.org JSON-LD is used on its own when it has a name,
   ingredients and a method; no AI is involved then. Otherwise the provider transcribes the source
   into the intermediate representation defined in `prompts.py`, using OpenAI Structured Outputs with
   a strict JSON Schema. The reply is untrusted: `validation.py` rejects anything not exactly that shape.
3. **Stage 2, canonical conversion** (`normalisation.py`, `mapping.py`). Deterministic Python only.
   Nothing is guessed: what the source did not give stays absent and is reported as missing; what
   cannot be mapped is kept as a recipe note.
4. **Provenance and report** (`provenance.py`). Each field is recorded as extracted, normalised,
   uncertain or missing. Ingredient and step rows carry their source wording and flags.
5. **Duplicates** (`duplicates.py`). Name, ingredient names, quantities of shared ingredients and
   method wording, compared locally.
6. **Review.** The draft is loaded into the ordinary recipe editor. Review notes travel with their
   rows as hidden form fields, so they survive adding, moving and removing rows.
7. **Save.** Only `AiImportService.save`, called from the review form, writes to the library, through
   `LibraryService.create_recipe`. Provenance is stored in the recipe under `extensions.ai_import`.

Jobs run on a single background worker. The job page polls a status fragment every two seconds.
Jobs still running when the app restarts are marked failed.

## Normalisation rules

| Source | Canonical | Notes |
| --- | --- | --- |
| 1 kg | 1000 g | original kept in `quantity_text` |
| 1 litre | 1000 ml | original kept |
| 1 tbsp | 15 ml | original kept |
| 1 tsp | 5 ml | original kept |
| 350 °F | 177 °C | rounded to a whole degree; only when the scale is stated |
| g, ml, each, pinch, clove, slice, sprig, can, jar, pack | unchanged | "1 tin" is stored as 1 can with the wording kept |
| cups, oz, lb, pints, sticks, handfuls, ranges, "to taste", gas marks | kept as text | never converted; flagged for review |

Mass is never converted to volume or the reverse. Times given as a range set no time. A yield is
never assumed. Nutrition is stored only with a stated basis, in kcal and grams; sodium is not salt.

## Provider

`provider.py` defines `ExtractionProvider` (`extract_json`, `test_connection`) and `ProviderError`
with a category the UI can explain. `openai_provider.py` implements it against the Responses API
(`POST /v1/responses` with `input_text`, `input_image` and `input_file` content, `text.format`
of type `json_schema` with `strict: true`, and `store: false`). The model is a setting. Rate limits,
5xx responses and network errors are retried twice with backoff.

HTTP is done with the standard library, so the key is handled in one place: read from the secret
store for each call, put in the `Authorization` header, never logged. Redirects are not followed.
Error text from the provider is redacted before it is logged or shown.

## Administration and credentials

- **Who is an administrator.** Every Home Assistant administrator. Supervisor's Ingress proxy
  reports the signed-in user's Home Assistant groups in `X-Remote-User-Groups` and discards any
  value the browser sent under that name; the app treats `system-admin` (which Supervisor also
  adds for the owner) as administrator. Supervisor versions before 2026.10.4 neither set nor
  strip that header, so a browser could forge it. The app therefore believes the header only after
  confirming the Supervisor version (`recipe_library/supervisor.py`: `GET /info` on the app's own
  Supervisor socket, or over the network with `SUPERVISOR_TOKEN`). If the version is older or
  cannot be read, the header is ignored, a warning is logged and the question is asked again
  five minutes later. A user whose administrator rights are removed in Home Assistant stops being
  an app administrator as soon as Supervisor stops reporting the group.
- **Additional administrators** can be listed in the app's Home Assistant configuration
  (`admin_users`, read from `/data/options.json`), which only Home Assistant administrators can
  edit. Entries match the Ingress user id or user name, never the display name. This works on
  any Supervisor version. `RECIPE_LIBRARY_ADMIN_USERS` adds entries for development.
- **Authorisation.** `web/authz.py::require_admin` guards every route in `web/routes/admin_ai.py`:
  no identity gives 401, a non-administrator 403.
- **CSRF.** The Ingress middleware already refuses cross-site writes. Administrative changes also
  need a token that is an HMAC of the administrator's user id under a secret in `/data/secrets`,
  sent as the `csrf_token` form field or `X-CSRF-Token` header.
- **Key storage.** `/data/secrets/openai_api_key`, mode 0600 in a 0700 directory, written atomically
  and read back. It is outside `/data/library`, so library exports and app-made backups cannot
  contain it. No endpoint returns it; status shows only `sk-••••••••••••1234`.
- **Not done: encryption at rest.** There is no key-management facility on the device that would
  protect an encryption key better than the file permissions protect the API key itself.
- **Home Assistant backups include `/data`**, and therefore the key.

## Fetching web pages

`url_fetcher.py` allows only `http` and `https`, resolves the host name itself, refuses unless every
resolved address is globally routable (no loopback, private, link-local, CGNAT, multicast, reserved,
or IPv6 forms that embed such IPv4 addresses), and then connects to the vetted address directly so a
second DNS answer cannot redirect it. Redirects are followed manually, at most five, each checked the
same way. Downloads are capped at 3 MB (also after decompression) and 20 seconds. Page content is
fenced and passed to the AI as data; the instructions tell it never to follow anything in a source.

## Settings, limits and retention

| Setting | Default | Range |
| --- | --- | --- |
| Model | `gpt-4o` | any model name |
| Largest upload | 20 MB | 1 to 50 |
| Most PDF pages | 30 | 1 to 100 |
| Request timeout | 120 s | 10 to 600 |

Up to 10 images per import, 60,000 characters of text, 40 recipes per source. Uploaded sources are
deleted when the last draft is saved, when the import is cancelled, or after 24 hours; they are
copied to `imports/originals/` only if the reviewer ticks the box. Usage totals and the last 100
import events (who, when, source kind, outcome, tokens; never content) are kept in
`/data/settings/ai-usage.json`.

## Decisions and limits

- **Spoon measures and kilograms are converted to ml and g on import**, as the feature definition's
  table specifies, even though `tsp`, `tbsp`, `kg` and `l` are valid canonical units. The source
  wording is kept and shown, and the reviewer can change it back.
- **Ounces and pounds are kept as text.** The specification lists four conversions; imperial mass is
  not among them.
- **Gas marks are not converted.**
- **Recipe-level oven temperature** is kept as a note when no step states that temperature, because
  attaching it to a step would be a guess.
- **One AI request per import.** A long document that exceeds the output limit fails with a message
  asking for fewer pages; it is not split automatically.
- **Images are sent as uploaded**, not resized.
- **Not verified against the real OpenAI API.** Request and response shapes follow the published API
  specification and are tested against stand-ins. The default model name may be out of date; Test
  connection reports an unavailable model.
