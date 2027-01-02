#!/usr/bin/env python3
"""Assemble a folder Home Assistant can build LOCALLY, for development and debugging only.

Production installs do not use this. Releases are built by GitHub Actions straight from the
repository and published to GHCR; users add the repository to Home Assistant and never build anything.

Use this when you want to try unreleased code on a Home Assistant instance: copy the output to
`local_apps/recipe_library/` there and Home Assistant builds the image itself from the included source.

    python scripts/package_ha_app.py                 # writes dist/recipe_library/

The output differs from the published app only in that it has no `image:` (so Home Assistant builds
it), carries the source version, and is named as a development build.
"""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "recipe_library"
# What the Dockerfile copies from the repository root.
SOURCE_ITEMS = ("pyproject.toml", "README.md", "requirements.txt", "requirements-build.txt", "src", "schema")


def source_version() -> str:
    text = (ROOT / "src" / "recipe_library" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise SystemExit("could not read __version__ from src/recipe_library/__init__.py")
    return match.group(1)


def development_config(config: str, version: str) -> str:
    """The app configuration for a local build: no pre-built image, and clearly not a release."""
    lines = []
    for line in config.splitlines():
        if line.startswith("image:") or line.startswith("# Pre-built multi-architecture image"):
            continue
        if line.startswith("# The latest PUBLISHED version") or line.startswith("# available on GHCR"):
            continue
        if line.startswith("version:"):
            line = f'version: "{version}"'
        elif line.startswith("name:"):
            line = "name: Recipe Library (development build)"
        lines.append(line)
    return "\n".join(lines) + "\n"


def package(output: Path) -> Path:
    if output.exists():
        shutil.rmtree(output)
    shutil.copytree(APP_DIR, output)
    config = output / "config.yaml"
    config.write_text(
        development_config(config.read_text(encoding="utf-8"), source_version()), encoding="utf-8"
    )

    # In this folder run.sh sits beside the Dockerfile, not under recipe_library/.
    dockerfile = output / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    if text.count("ARG APP_DIR=recipe_library") != 1:
        raise SystemExit("recipe_library/Dockerfile no longer declares ARG APP_DIR=recipe_library")
    dockerfile.write_text(text.replace("ARG APP_DIR=recipe_library", "ARG APP_DIR=."), encoding="utf-8")

    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    for item in SOURCE_ITEMS:
        source = ROOT / item
        if source.is_dir():
            shutil.copytree(source, output / item, ignore=ignore)
        else:
            shutil.copy2(source, output / item)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "recipe_library")
    arguments = parser.parse_args()
    output = package(arguments.output)
    print(f"Development build of Recipe Library {source_version()} written to {output}")
    print("For development only. Production releases are published by GitHub Actions.")


if __name__ == "__main__":
    main()
