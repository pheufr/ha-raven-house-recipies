"""Schema.org Recipe (JSON-LD).

An interoperability projection: it carries what most recipe sites and apps understand, and
leaves out household metadata such as revisions, contributors and structured quantities.
"""

from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from typing import Any

from recipe_library.services.import_export.base import Adapter, Capabilities, Converted, ImportFile, stable_id
from recipe_library.services.import_export.text import (
    format_iso_duration,
    parse_amount,
    parse_duration_minutes,
    parse_ingredient_line,
    parse_yield,
)
from recipe_library.services.scaling import format_amount, ingredient_amount
from recipe_library.services.validation import SCHEMA_VERSION, is_date_time, is_uri, is_uuid

Record = dict[str, Any]

_NUTRITION_FIELDS = {
    "calories": "energy_kcal",
    "proteinContent": "protein_g",
    "carbohydrateContent": "carbohydrate_g",
    "sugarContent": "sugars_g",
    "fatContent": "fat_g",
    "saturatedFatContent": "saturates_g",
    "fiberContent": "fibre_g",
}
_NUTRITION_UNITS = {key: "kcal" if key == "calories" else "g" for key in _NUTRITION_FIELDS}
_DIETS = {
    "VegetarianDiet": "vegetarian",
    "VeganDiet": "vegan",
    "GlutenFreeDiet": "gluten_free",
}
_COURSES = {
    "breakfast": "breakfast", "brunch": "brunch", "starter": "starter", "appetizer": "starter",
    "main": "main", "main course": "main", "main dish": "main", "dinner": "main", "entree": "main",
    "side": "side", "side dish": "side", "dessert": "dessert", "snack": "snack",
    "drink": "drink", "beverage": "drink",
}  # fmt: skip
_YIELD_WORDS = {
    "servings": "servings", "portions": "portions", "pieces": "pieces",
    "loaves": "loaves", "cakes": "cakes", "batches": "batches",
}  # fmt: skip
_IGNORED_KEYS = {"@context", "@type", "@id"}


def _as_list(value: object) -> list[Any]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def _types(node: object) -> set[str]:
    if not isinstance(node, dict):
        return set()
    return {str(t).rsplit("/", 1)[-1] for t in _as_list(node.get("@type"))}


def _text(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("text") or ""
    return " ".join(str(value).split()) if value not in (None, "") else ""


def _split_words(value: object) -> list[str]:
    """Categories and keywords arrive as a list or as one comma-separated string."""
    words: list[str] = []
    for entry in _as_list(value):
        for part in str(_text(entry) if isinstance(entry, dict) else entry).split(","):
            cleaned = " ".join(part.split())
            if cleaned and cleaned not in words:
                words.append(cleaned)
    return words


class _JsonLdScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[str] = []
        self._collecting = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and (dict(attrs).get("type") or "").lower() == "application/ld+json":
            self._collecting = True
            self.blocks.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._collecting = False

    def handle_data(self, data: str) -> None:
        if self._collecting:
            self.blocks[-1] += data


def find_recipes(document: object) -> list[Record]:
    """Every Recipe node in a JSON-LD document, including inside @graph and nested lists."""
    found: list[Record] = []
    if isinstance(document, list):
        for entry in document:
            found += find_recipes(entry)
    elif isinstance(document, dict):
        if "Recipe" in _types(document):
            found.append(document)
        else:
            found += find_recipes(document.get("@graph"))
            found += find_recipes(document.get("mainEntity"))
    return found


def _load_documents(file: ImportFile) -> list[Any]:
    text = file.read_bytes().decode("utf-8-sig", errors="replace")
    if text.lstrip()[:1] in {"{", "["}:
        return [json.loads(text)]
    parser = _JsonLdScripts()
    parser.feed(text)
    documents = []
    for block in parser.blocks:
        try:
            documents.append(json.loads(block))
        except ValueError:
            continue
    return documents


def _how_to_step(step: Record) -> Record:
    return {"@type": "HowToStep", "text": step["text"]}


class SchemaOrgAdapter(Adapter):
    capabilities = Capabilities(
        id="schema-org",
        name="Schema.org Recipe (JSON-LD)",
        can_import=True,
        can_export=True,
        lossless=False,
        notes=(
            "Reads a Recipe from a .json/.jsonld file or from the JSON-LD embedded in a saved web page. "
            "Ingredient lines are parsed into metric quantities where that is unambiguous; cups, ounces, "
            "ranges and similar are kept as text. Remote images are not downloaded. Exports omit "
            "household metadata such as revisions and contributors."
        ),
        extensions=(".json", ".jsonld", ".html", ".htm"),
    )

    def detect(self, file: ImportFile) -> bool:
        if file.suffix not in self.capabilities.extensions:
            return False
        try:
            return any(find_recipes(document) for document in _load_documents(file))
        except (ValueError, OSError):
            return False

    def read(self, file: ImportFile) -> tuple[list[Converted], list[str]]:
        recipes = [recipe for document in _load_documents(file) for recipe in find_recipes(document)]
        return [self.to_canonical(recipe) for recipe in recipes], []

    # ------------------------------------------------------------------ import

    def to_canonical(self, raw: Record) -> Converted:
        name = _text(raw.get("name")) or "Untitled recipe"
        result = Converted(label=name)
        used: set[str] = {"name"}
        extras: Record = {}

        url_keys = ("url", "isBasedOn", "mainEntityOfPage", "@id")
        source_url = next((raw[key] for key in url_keys if isinstance(raw.get(key), str) and raw[key]), None)
        digest = hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()
        identifier = raw.get("identifier")
        if is_uuid(identifier):
            # Written by this app's own export: keep the recipe's identity so re-imports are recognised.
            used.add("identifier")
        recipe: Record = {
            "schema_version": SCHEMA_VERSION,
            "id": identifier
            if is_uuid(identifier)
            else stable_id(self.capabilities.id, source_url or digest),
            "name": name,
            "status": "active",
            "classification": {},
            "timing": {},
        }
        if _text(raw.get("description")):
            recipe["description"] = _text(raw["description"])
            used.add("description")

        recipe["yield"], note = parse_yield(raw.get("recipeYield"))
        if note:
            result.review.append(note)
        used.add("recipeYield")

        for key, target in (
            ("prepTime", "prep_minutes"),
            ("cookTime", "cook_minutes"),
            ("totalTime", "total_minutes"),
        ):
            if raw.get(key) in (None, ""):
                continue
            minutes = parse_duration_minutes(raw[key])
            if minutes is None:
                result.review.append(f"{key} “{raw[key]}” was not understood and was left out")
            else:
                recipe["timing"][target] = minutes
                used.add(key)

        categories = _split_words(raw.get("recipeCategory"))
        if categories:
            recipe["classification"]["categories"] = categories
            course = next((_COURSES[c.lower()] for c in categories if c.lower() in _COURSES), None)
            if course:
                recipe["classification"]["course"] = course
            used.add("recipeCategory")
        tags = _split_words(raw.get("keywords"))
        if tags:
            recipe["classification"]["tags"] = tags
            used.add("keywords")
        cuisine = ", ".join(_split_words(raw.get("recipeCuisine")))
        if cuisine:
            recipe["classification"]["cuisine"] = cuisine
            used.add("recipeCuisine")

        items = []
        for line in _as_list(raw.get("recipeIngredient") or raw.get("ingredients")):
            parsed = parse_ingredient_line(_text(line))
            if not parsed.item["name"]:
                continue
            items.append(parsed.item)
            if parsed.review:
                result.review.append(f"ingredient “{_text(line)}”: {parsed.review}")
        if items:
            recipe["ingredients"] = [{"name": "", "items": items}]
            used.add("recipeIngredient" if "recipeIngredient" in raw else "ingredients")
        else:
            recipe["ingredients"] = []

        recipe["instructions"] = self._sections(raw.get("recipeInstructions"))
        if recipe["instructions"]:
            used.add("recipeInstructions")

        nutrition = raw.get("nutrition")
        if isinstance(nutrition, dict):
            values = {
                target: amount
                for key, target in _NUTRITION_FIELDS.items()
                if (amount := parse_amount(nutrition.get(key))) is not None
            }
            if values:
                recipe["nutrition"] = {"basis": "per_serving", **values, "source": "Schema.org import"}
                used.add("nutrition")
                result.review.append("nutrition was taken as per serving; check it against the source")
            leftover = {
                k: v
                for k, v in nutrition.items()
                if k not in _NUTRITION_FIELDS and k not in _IGNORED_KEYS and v
            }
            if leftover:
                extras["nutrition"] = leftover
                result.unmapped_fields += [f"nutrition.{key}" for key in sorted(leftover)]

        dietary = {}
        for diet in _as_list(raw.get("suitableForDiet")):
            flag = _DIETS.get(str(diet).rsplit("/", 1)[-1])
            if flag:
                dietary[flag] = True
        if dietary:
            recipe["dietary"] = dietary
            used.add("suitableForDiet")

        source: Record = {"type": "website" if source_url else "other", "imported_from": "schema.org"}
        if source_url and is_uri(source_url):
            source["url"] = source_url
            used.update(key for key in url_keys if raw.get(key) == source_url)
        author = ", ".join(filter(None, (_text(a) for a in _as_list(raw.get("author")))))
        if author:
            source["author"] = author
            used.add("author")
        publisher = _text(raw.get("publisher"))
        if publisher:
            source["name"] = publisher
            used.add("publisher")
        recipe["source"] = source

        if raw.get("image"):
            result.missing_media.append("the source image is a remote link and was not downloaded")

        for key, value in raw.items():
            if key not in used and key not in _IGNORED_KEYS and value not in (None, "", [], {}):
                extras[key] = value
                result.unmapped_fields.append(key)
        if extras:
            # Nothing is thrown away: fields with no canonical home travel with the recipe.
            recipe["extensions"] = {"schema_org": extras}
        result.mapped_fields = sorted(used & set(raw))
        result.unmapped_fields.sort()
        result.recipe = recipe
        return result

    @staticmethod
    def _sections(value: object) -> list[Record]:
        sections: list[Record] = []
        loose: list[Record] = []

        def step(node: object) -> Record | None:
            text = _text(node.get("text") or node.get("name")) if isinstance(node, dict) else _text(node)
            return {"text": text} if text else None

        if isinstance(value, str):
            value = [line for line in re.split(r"\n+", value) if line.strip()]
        for node in _as_list(value):
            if "HowToSection" in _types(node):
                steps = [s for s in (step(child) for child in _as_list(node.get("itemListElement"))) if s]
                if steps:
                    sections.append({"name": _text(node.get("name")), "steps": steps})
            else:
                converted = step(node)
                if converted:
                    loose.append(converted)
        if loose:
            sections.insert(0, {"name": "", "steps": loose})
        return sections

    # ------------------------------------------------------------------ export

    def from_canonical(self, recipe: Record) -> Record:
        classification = recipe["classification"]
        timing = recipe["timing"]
        document: Record = {
            "@context": "https://schema.org",
            "@type": "Recipe",
            "identifier": recipe["id"],
            "name": recipe["name"],
        }
        if recipe.get("description"):
            document["description"] = recipe["description"]

        recipe_yield = recipe["yield"]
        label = recipe_yield.get("unit_label") or _YIELD_WORDS.get(recipe_yield["unit"], "")
        document["recipeYield"] = format_amount(recipe_yield["quantity"], None) + (
            f" {label}" if label else ""
        )

        for key, target in (
            ("prep_minutes", "prepTime"),
            ("cook_minutes", "cookTime"),
            ("total_minutes", "totalTime"),
        ):
            if key in timing:
                document[target] = format_iso_duration(timing[key])
        if classification.get("categories"):
            document["recipeCategory"] = classification["categories"]
        if classification.get("cuisine"):
            document["recipeCuisine"] = classification["cuisine"]
        if classification.get("tags"):
            document["keywords"] = ", ".join(classification["tags"])

        document["recipeIngredient"] = [
            self._ingredient_line(item) for group in recipe["ingredients"] for item in group["items"]
        ]
        sections = recipe["instructions"]
        if len(sections) == 1 and not sections[0]["name"]:
            document["recipeInstructions"] = [_how_to_step(step) for step in sections[0]["steps"]]
        else:
            document["recipeInstructions"] = [
                {
                    "@type": "HowToSection",
                    "name": section["name"],
                    "itemListElement": [_how_to_step(step) for step in section["steps"]],
                }
                for section in sections
            ]

        nutrition = recipe.get("nutrition")
        if nutrition and nutrition["basis"] in {"per_serving", "per_100g"}:
            # Schema.org has no "whole recipe" basis, so those figures are not exported at all.
            node: Record = {"@type": "NutritionInformation"}
            node["servingSize"] = "1 serving" if nutrition["basis"] == "per_serving" else "100 g"
            for key, source_key in _NUTRITION_FIELDS.items():
                if source_key in nutrition:
                    node[key] = f"{format_amount(nutrition[source_key], None)} {_NUTRITION_UNITS[key]}"
            document["nutrition"] = node

        diets = [
            f"https://schema.org/{diet}"
            for diet, flag in _DIETS.items()
            if (recipe.get("dietary") or {}).get(flag)
        ]
        if diets:
            document["suitableForDiet"] = diets

        source = recipe.get("source") or {}
        if source.get("author"):
            document["author"] = {"@type": "Person", "name": source["author"]}
        if source.get("url"):
            document["isBasedOn"] = source["url"]
        if source.get("name"):
            document["publisher"] = {"@type": "Organization", "name": source["name"]}
        for key, target in (("created_at", "dateCreated"), ("updated_at", "dateModified")):
            if is_date_time(recipe["metadata"].get(key)):
                document[target] = recipe["metadata"][key]
        return document

    @staticmethod
    def _ingredient_line(item: Record) -> str:
        amount = ingredient_amount(item.get("quantity"), item.get("unit"), item.get("quantity_text"))
        if item.get("unit") == "to_taste" and item.get("quantity") is None and not item.get("quantity_text"):
            line = f"{item['name']}, to taste"
        else:
            line = " ".join(part for part in (amount, item.get("size"), item["name"]) if part)
        if item.get("preparation"):
            line += f", {item['preparation']}"
        if item.get("optional"):
            line += " (optional)"
        return line
