from __future__ import annotations

import re
from pathlib import Path

import yaml

import recipe_library
from recipe_library.config import DEFAULT_PORT, SUPERVISOR_INGRESS_PROXY, Settings

ROOT = Path(__file__).parent.parent
APP_DIR = ROOT / "recipe_library"
PINNED_BASE = r"ghcr\.io/home-assistant/base-python:[\w.]+-alpine[\w.]+-\d{4}\.\d+\.\d+"


def config() -> dict:
    return yaml.safe_load((APP_DIR / "config.yaml").read_text())


def version_tuple(version: str) -> tuple[int, ...]:
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    return tuple(int(part) for part in version.split("."))


def test_repository_can_be_added_to_home_assistant_as_it_is() -> None:
    repository = yaml.safe_load((ROOT / "repository.yaml").read_text())
    assert repository["name"] and repository["url"] == config()["url"]
    # Supervisor finds apps by their config.yaml, so there must be exactly one and no stray look-alikes.
    configs = [p for p in ROOT.rglob("config.y*ml") if not {".venv", "dist", ".git"} & set(p.parts)]
    assert configs == [APP_DIR / "config.yaml"]
    for name in ("DOCS.md", "CHANGELOG.md", "apparmor.txt", "run.sh", "Dockerfile", "translations/en.yaml"):
        assert (APP_DIR / name).is_file(), name


def test_app_is_ingress_only_with_private_data_storage() -> None:
    app = config()
    assert app["ingress"] is True
    assert app["ingress_port"] == DEFAULT_PORT == Settings().port
    assert "ports" not in app, "the app must not publish a host port"
    assert not app.get("host_network", False)
    assert app["map"] == [{"type": "data", "read_only": False}], "only the app's own data, never /config"
    assert app["panel_admin"] is False, "every household member gets the sidebar entry"
    assert app["init"] is False
    assert set(app["arch"]) == {"aarch64", "amd64"}


def test_app_installs_a_pre_built_image_selected_by_version() -> None:
    image = config()["image"]
    assert image == "ghcr.io/pheufr/recipe-library"
    assert ":" not in image and "{arch}" not in image, "Home Assistant adds the version tag; no :latest"
    assert image == image.lower(), "GHCR image names must be lower case"


def test_published_version_never_runs_ahead_of_the_source() -> None:
    """config.yaml is what users are offered. Only the release workflow raises it, once the image is out."""
    published = version_tuple(config()["version"])
    assert published <= version_tuple(recipe_library.__version__)


def test_the_source_version_has_release_notes() -> None:
    """Written for that version, or waiting under Unreleased for the release workflow to rename."""
    changelog = (APP_DIR / "CHANGELOG.md").read_text()
    headings = rf"^## ({re.escape(recipe_library.__version__)}|Unreleased)$"
    assert re.search(headings, changelog, re.MULTILINE)


def test_additional_administrators_can_be_named_in_the_app_configuration_and_none_are_by_default() -> None:
    app = config()
    assert app["options"] == {"admin_users": []}
    assert app["schema"] == {"admin_users": ["str"]}
    translations = yaml.safe_load((APP_DIR / "translations" / "en.yaml").read_text())
    assert set(translations["configuration"]) == set(app["schema"])


def test_default_trust_is_exactly_the_supervisor_proxy() -> None:
    settings = Settings()
    assert settings.trusted_proxies == {SUPERVISOR_INGRESS_PROXY} == {"172.30.32.2"}
    assert settings.allow_untrusted_peers is False


def test_dockerfile_builds_from_the_repository_with_pinned_inputs() -> None:
    dockerfile = (APP_DIR / "Dockerfile").read_text()
    external = [ref for ref in re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE) if "/" in ref]
    assert len(external) == 2 and len(set(external)) == 1, "build and runtime stages use one base image"
    assert re.fullmatch(PINNED_BASE, external[0])
    assert dockerfile.count("--require-hashes") == 2, "runtime and build dependencies are both hash-locked"
    assert "BUILD_FROM" not in dockerfile.replace("no longer supplies BUILD_FROM", "")

    # Everything it copies from the build context exists in the repository and is let through .dockerignore.
    allowed = {
        line[1:].rstrip("/")
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.startswith("!")
    }
    for source in re.findall(r"^COPY (?!--from)(.+) \S+$", dockerfile, re.MULTILINE):
        for item in source.replace("${APP_DIR}", "recipe_library").split():
            assert (ROOT / item).exists(), item
            assert item in allowed, f"{item} is excluded by .dockerignore"
    assert {"aarch64", "amd64"} == set(re.findall(r'^LABEL io\.hass\.arch="(\w+)"', dockerfile, re.MULTILINE))


def test_apparmor_profile_is_named_after_the_slug_and_only_opens_what_the_app_uses() -> None:
    profile = (APP_DIR / "apparmor.txt").read_text()
    assert f"profile {config()['slug']} " in profile
    assert "/data/** rwk," in profile
    assert not re.search(r"^\s*(capability|mount|ptrace)\b", profile, re.MULTILINE)
    assert not re.search(r"^\s*/(config|share|ssl|media|backup)/", profile, re.MULTILINE)


def test_no_data_is_kept_outside_the_data_volume() -> None:
    """Everything the app writes is under the one directory Supervisor persists across updates."""
    settings = Settings()
    assert settings.data_dir == Path("/data")
    for path in (
        settings.library_dir,
        settings.cache_dir,
        settings.backups_dir,
        settings.secrets_dir,
        settings.settings_dir,
        settings.options_path,
    ):
        assert path.is_relative_to(settings.data_dir), path
    assert "RECIPE_LIBRARY_DATA_DIR=/data" in (APP_DIR / "run.sh").read_text()
