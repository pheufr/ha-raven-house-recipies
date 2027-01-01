from __future__ import annotations

import re
from pathlib import Path

import yaml

import recipe_library
from recipe_library.config import DEFAULT_PORT, SUPERVISOR_INGRESS_PROXY, Settings

APP_DIR = Path(__file__).parent.parent / "ha_app" / "recipe_library"


def config() -> dict:
    return yaml.safe_load((APP_DIR / "config.yaml").read_text())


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


def test_administrators_are_named_in_the_app_configuration_and_nobody_is_one_by_default() -> None:
    app = config()
    assert app["options"] == {"admin_users": []}
    assert app["schema"] == {"admin_users": ["str"]}
    translations = yaml.safe_load((APP_DIR / "translations" / "en.yaml").read_text())
    assert set(translations["configuration"]) == set(app["schema"])


def test_app_version_matches_the_python_package() -> None:
    assert config()["version"] == recipe_library.__version__


def test_default_trust_is_exactly_the_supervisor_proxy() -> None:
    settings = Settings()
    assert settings.trusted_proxies == {SUPERVISOR_INGRESS_PROXY} == {"172.30.32.2"}
    assert settings.allow_untrusted_peers is False


def test_dockerfile_pins_its_base_image_and_apparmor_profile_is_named_after_the_slug() -> None:
    dockerfile = (APP_DIR / "Dockerfile").read_text()
    base = re.search(r"^FROM (\S+)$", dockerfile, re.MULTILINE)
    assert base and re.fullmatch(
        r"ghcr\.io/home-assistant/base-python:[\w.]+-alpine[\w.]+-\d{4}\.\d+\.\d+", base.group(1)
    )
    assert "BUILD_FROM" not in dockerfile.replace("no longer supplies BUILD_FROM", "")
    assert "--require-hashes" in dockerfile

    profile = (APP_DIR / "apparmor.txt").read_text()
    assert f"profile {config()['slug']} " in profile
