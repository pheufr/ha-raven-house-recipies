"""Formats that are recognised but deliberately not converted.

docs/IMPORT_EXPORT.md forbids guessing at third-party formats: Paprika may only be supported from
verified documentation or real exports, and Recipe Keeper has no documented contract at all. Until
sample exports are added to the test fixtures, these adapters say so instead of importing wrongly.
"""

from __future__ import annotations

from recipe_library.services.import_export.base import Adapter, Capabilities, ImportFile


class PaprikaAdapter(Adapter):
    capabilities = Capabilities(
        id="paprika",
        name="Paprika",
        can_import=False,
        can_export=False,
        lossless=False,
        notes=(
            "Not supported yet. Paprika's export format has no published specification, and this build has "
            "no real Paprika export to verify against. Files ending in .paprikarecipes are recognised and "
            "refused rather than imported on a guess."
        ),
        extensions=(".paprikarecipes", ".paprikarecipe"),
    )

    def detect(self, file: ImportFile) -> bool:
        return file.suffix in self.capabilities.extensions


class RecipeKeeperAdapter(Adapter):
    capabilities = Capabilities(
        id="recipe-keeper",
        name="Recipe Keeper",
        can_import=False,
        can_export=False,
        lossless=False,
        notes=(
            "Not supported in either direction. Recipe Keeper has no documented interchange contract, and "
            "none will be invented here. A sample export and current official documentation are needed "
            "before an adapter can be written."
        ),
    )

    def detect(self, file: ImportFile) -> bool:
        return False
