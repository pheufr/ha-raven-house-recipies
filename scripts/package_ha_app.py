#!/usr/bin/env python3
"""Assemble the self-contained Home Assistant app folder.

Home Assistant builds a local app from the folder that holds its config.yaml, so everything the
Dockerfile needs has to be inside that folder. This script copies ha_app/recipe_library/ to
dist/recipe_library/ and adds app/ with the application wheel and its hash-locked requirements.

    python scripts/package_ha_app.py          # dist/recipe_library/
    python scripts/package_ha_app.py --zip    # also dist/recipe_library-<version>.zip
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "ha_app" / "recipe_library"


def package_version() -> str:
    text = (ROOT / "src" / "recipe_library" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise SystemExit("could not read __version__ from src/recipe_library/__init__.py")
    return match.group(1)


def app_version() -> str:
    text = (SOURCE / "config.yaml").read_text(encoding="utf-8")
    match = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', text, re.MULTILINE)
    if match is None:
        raise SystemExit("could not read version from ha_app/recipe_library/config.yaml")
    return match.group(1)


def build_wheel(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if shutil.which("uv"):
        command = ["uv", "build", "--wheel", "--out-dir", str(target), str(ROOT)]
    else:
        command = [sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(target), str(ROOT)]
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    (target / ".gitignore").unlink(missing_ok=True)  # uv drops one into its output directory
    wheels = list(target.glob("recipe_library-*.whl"))
    if len(wheels) != 1:
        raise SystemExit(f"expected exactly one wheel in {target}, found {len(wheels)}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "recipe_library")
    parser.add_argument("--zip", action="store_true", help="also write a ZIP of the folder next to it")
    arguments = parser.parse_args()

    version = package_version()
    if app_version() != version:
        raise SystemExit(f"version mismatch: config.yaml says {app_version()}, the package says {version}")

    output: Path = arguments.output
    if output.exists():
        shutil.rmtree(output)
    shutil.copytree(SOURCE, output)
    build_wheel(output / "app")
    shutil.copy2(ROOT / "requirements.txt", output / "app" / "requirements.txt")
    print(f"Packaged Recipe Library {version} in {output}")

    if arguments.zip:
        archive = shutil.make_archive(
            str(output.parent / f"recipe_library-{version}"), "zip", output.parent, output.name
        )
        print(f"Wrote {archive}")


if __name__ == "__main__":
    main()
