#!/usr/bin/env python3
"""Release rules for the Home Assistant app, used by the release workflow and checked by the tests.

Every push to the default branch that changes the app is released automatically. The app's
`config.yaml` `version` is what Home Assistant offers to users, and Home Assistant pulls the image
tagged with exactly that version. So the order of a release matters:

    plan         is there anything to release, and under which version
    resolve      never reuse a version whose image was already built from another commit
    stamp        write the version and its changelog section into the source being built
    check-image  the published image must be complete and pullable by anyone, with no credentials
    set-version  only then is the version written to config.yaml, which makes it visible to users
    notes        the changelog section for the GitHub release

The version is the one in `__version__` when a commit raised it above the last release. Otherwise
it is the last release plus one: a patch by default, a minor or major step when a commit message
since the last release contains `#minor` or `#major`.

Standard library only, so the workflow can run it without installing anything.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "recipe_library"
CONFIG = APP_DIR / "config.yaml"
CHANGELOG = APP_DIR / "CHANGELOG.md"
PACKAGE_INIT = ROOT / "src" / "recipe_library" / "__init__.py"

UNPUBLISHED = "0.0.0"
# What goes into the image or into the app's page in Home Assistant. A push that changes none of
# these is not released. The changelog alone is not a reason to release either.
RELEASE_PATHS = (
    "src",
    "schema",
    "recipe_library",
    "pyproject.toml",
    "requirements.txt",
    "requirements-build.txt",
    ".dockerignore",
)
_NOT_A_REASON_TO_RELEASE = ("recipe_library/CHANGELOG.md",)
RELEASE_COMMIT_PREFIX = "chore(release): "
BUMPS = ("patch", "minor", "major")
UNRELEASED = "Unreleased"
_REVISION_LABEL = "org.opencontainers.image.revision"
_SOURCE_VERSION = re.compile(r'^__version__ = "([^"]+)"', re.MULTILINE)
_TAG = re.compile(r"^v(\d+\.\d+\.\d+)$")
_BUMP_MARKER = re.compile(r"(?<![\w#])#(major|minor)\b")
REQUIRED_PLATFORMS = {"amd64": "linux/amd64", "aarch64": "linux/arm64"}
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_IMAGE = re.compile(r"^ghcr\.io/[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$")
_VERSION_LINE = re.compile(r'^version: "?([^"\n]+)"?[ \t]*$', re.MULTILINE)
_IMAGE_LINE = re.compile(r'^image: "?([^"\s]+)"?[ \t]*$', re.MULTILINE)
_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
_MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)

# (url, headers) -> (status, body). Replaced in tests; the real one never follows redirects itself.
Fetch = Callable[[str, dict[str, str]], tuple[int, bytes]]


class ReleaseError(Exception):
    """A release rule is not met. The message says what to do about it."""


class ImageUnavailable(ReleaseError):
    """The registry has no such image, or will not show it to this client."""


def parse_version(text: str) -> tuple[int, int, int]:
    if not _VERSION.match(text):
        raise ReleaseError(f"“{text}” is not a version of the form MAJOR.MINOR.PATCH")
    major, minor, patch = (int(part) for part in text.split("."))
    return major, minor, patch


def source_version(root: Path = ROOT) -> str:
    text = (root / PACKAGE_INIT.relative_to(ROOT)).read_text(encoding="utf-8")
    match = _SOURCE_VERSION.search(text)
    if match is None:
        raise ReleaseError("could not read __version__ from src/recipe_library/__init__.py")
    return match.group(1)


def published_version(root: Path = ROOT) -> str:
    """The version the app repository currently offers to Home Assistant."""
    matches = _VERSION_LINE.findall((root / CONFIG.relative_to(ROOT)).read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise ReleaseError("recipe_library/config.yaml must have exactly one top-level `version:` line")
    return str(matches[0])


def image_name(root: Path = ROOT) -> str:
    matches = _IMAGE_LINE.findall((root / CONFIG.relative_to(ROOT)).read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise ReleaseError("recipe_library/config.yaml must have exactly one top-level `image:` line")
    image = str(matches[0])
    if not _IMAGE.match(image):
        raise ReleaseError(
            f"image “{image}” must be a lower-case ghcr.io/<owner>/<name> reference with no tag: "
            "Home Assistant adds the version as the tag itself"
        )
    return image


def changelog_section(version: str, root: Path = ROOT) -> str:
    """The body of the `## <version>` section of the app changelog."""
    match = _changelog_body((root / CHANGELOG.relative_to(ROOT)).read_text(encoding="utf-8"), version)
    if match is None or not match.group(1).strip():
        raise ReleaseError(
            f"recipe_library/CHANGELOG.md has no “## {version}” section describing the release"
        )
    return match.group(1).strip()


# ---------------------------------------------------------------------- what to release


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ReleaseError(f"git {' '.join(arguments[:2])} failed: {result.stderr.strip()}")
    return result.stdout


def last_release(root: Path = ROOT) -> str | None:
    """The highest version that has a release tag, wherever in the history that tag is."""
    versions = [
        m.group(1) for line in _git(root, "tag", "--list", "v*").splitlines() if (m := _TAG.match(line))
    ]
    return max(versions, key=parse_version, default=None)


def _range(previous: str | None, sha: str) -> str:
    return f"v{previous}..{sha}" if previous else sha


def commits_to_release(previous: str | None, sha: str, root: Path = ROOT) -> list[str]:
    """Subjects of the commits since the last release that change the app, oldest first.

    The release workflow's own commits are left out, so a finished release leaves nothing to release.
    """
    paths = [*RELEASE_PATHS, *(f":(exclude){path}" for path in _NOT_A_REASON_TO_RELEASE)]
    log = _git(root, "log", "--no-merges", "--reverse", "--format=%s", _range(previous, sha), "--", *paths)
    return [line for line in log.splitlines() if line and not line.startswith(RELEASE_COMMIT_PREFIX)]


def requested_bump(previous: str | None, sha: str, root: Path = ROOT) -> str:
    """The largest step asked for by a `#major` or `#minor` in any commit message since the last release."""
    asked = set(_BUMP_MARKER.findall(_git(root, "log", "--format=%B", _range(previous, sha)).lower()))
    return "major" if "major" in asked else "minor" if "minor" in asked else "patch"


def bump(version: str, kind: str) -> str:
    major, minor, patch = parse_version(version)
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    if kind == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ReleaseError(f"“{kind}” is not one of {', '.join(BUMPS)}")


def next_version(source: str, released: str | None, kind: str) -> str:
    """A version raised by hand in the source is used as it is; otherwise the last release is stepped."""
    if released is None or parse_version(source) > parse_version(released):
        parse_version(source)
        return source
    return bump(released, kind)


def plan(sha: str = "HEAD", kind: str = "auto", root: Path = ROOT) -> dict[str, str]:
    """Decide whether `sha` should be released, and as which version."""
    previous = last_release(root)
    published = published_version(root)
    image = image_name(root)
    subjects = commits_to_release(previous, sha, root)
    if not subjects:
        return {
            "release": "false",
            "image": image,
            "reason": f"nothing in the app has changed since v{previous}"
            if previous
            else "there is nothing to release yet",
        }
    released = max(
        (v for v in (previous, published) if v and v != UNPUBLISHED), key=parse_version, default=None
    )
    step = requested_bump(previous, sha, root) if kind == "auto" else kind
    version = next_version(source_version(root), released, step)
    return {
        "release": "true",
        "version": version,
        "image": image,
        "previous": released or "",
        "reason": f"{len(subjects)} commit(s) change the app since "
        + (f"v{previous}" if previous else "the start of the repository"),
    }


def _changelog_body(text: str, heading: str) -> re.Match[str] | None:
    return re.search(rf"^## {re.escape(heading)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)


def stamp(version: str, subjects: list[str], root: Path = ROOT) -> None:
    """Make the source say it is `version`, with a changelog section describing it.

    Notes written by hand win: a `## <version>` section, else a `## Unreleased` section, which is
    renamed. Only when neither exists are the commit subjects used.
    """
    parse_version(version)
    init = root / PACKAGE_INIT.relative_to(ROOT)
    # Never lowered: the default branch may already be working on a later version.
    if parse_version(source_version(root)) < parse_version(version):
        init.write_text(
            _SOURCE_VERSION.sub(f'__version__ = "{version}"', init.read_text(encoding="utf-8"), count=1),
            encoding="utf-8",
        )
    path = root / CHANGELOG.relative_to(ROOT)
    text = path.read_text(encoding="utf-8")
    existing = _changelog_body(text, version)
    if existing is not None and existing.group(1).strip():
        return
    unreleased = _changelog_body(text, UNRELEASED)
    lines = list(dict.fromkeys(_one_line(subject) for subject in subjects))[:30]
    notes = "\n".join(f"- {line}" for line in lines if line) or "- Maintenance release."
    if existing is not None:
        text = text[: existing.start(1)] + f"\n{notes}\n\n" + text[existing.end(1) :]
    elif unreleased is not None and unreleased.group(1).strip():
        text = text[: unreleased.start()] + f"## {version}\n" + text[unreleased.start(1) :]
    else:
        first = re.search(r"^## (?!Unreleased\b)", text, re.MULTILINE)
        position = first.start() if first else len(text)
        lead = "" if first or text.endswith("\n\n") else "\n" if text.endswith("\n") else "\n\n"
        text = text[:position] + f"{lead}## {version}\n\n{notes}\n\n" + text[position:]
    path.write_text(text, encoding="utf-8")


def _one_line(subject: str) -> str:
    return re.sub(r"\s+", " ", subject).strip()[:200]


def set_version(version: str, root: Path = ROOT) -> bool:
    """Offer `version` to Home Assistant users. Returns False when it was already the published version."""
    parse_version(version)
    current = published_version(root)
    if current == version:
        return False
    if parse_version(current) > parse_version(version):
        raise ReleaseError(f"refusing to move the published version backwards from {current} to {version}")
    path = root / CONFIG.relative_to(ROOT)
    path.write_text(
        _VERSION_LINE.sub(f'version: "{version}"', path.read_text(encoding="utf-8"), count=1),
        encoding="utf-8",
    )
    return True


# ---------------------------------------------------------------------- the published image


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_fetch(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
    """GET without credentials other than `headers`. Blob redirects are followed without the token."""
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(4):
        request = urllib.request.Request(url, headers=headers)  # noqa: S310 - https registry URLs only
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            location = error.headers.get("Location") if error.headers else None
            if error.code in {301, 302, 303, 307, 308} and location:
                # Registries hand blobs off to a storage host that must not be sent the registry token.
                url, headers = location, {}
                continue
            return error.code, error.read()
    raise ReleaseError(f"too many redirects fetching {url}")


def _split_image(image: str) -> tuple[str, str]:
    registry, _, name = image.partition("/")
    return registry, name


def _not_public(image: str, version: str) -> ImageUnavailable:
    registry, name = _split_image(image)
    package = name.rsplit("/", 1)[-1]
    return ImageUnavailable(
        f"{image}:{version} cannot be pulled without credentials, so Home Assistant could not install it.\n"
        f"If this is the first release, the {registry} package is still private. Make it public once:\n"
        f"  GitHub -> your profile -> Packages -> {package} -> Package settings"
        " -> Change visibility -> Public\n"
        "then re-run this job. The image is already built and will not be rebuilt. "
        "The app version has NOT been published, so nobody is offered it yet."
    )


def inspect_image(
    image: str,
    version: str,
    fetch: Fetch | None = None,
    credentials: tuple[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """Labels of each platform's image under `image:version`.

    Without `credentials` the registry is read exactly as an anonymous client, such as Home
    Assistant, would read it.
    """
    fetch = fetch or http_fetch
    registry, name = _split_image(image)
    login = {}
    if credentials:
        login = {"Authorization": "Basic " + base64.b64encode(":".join(credentials).encode()).decode()}
    status, body = fetch(f"https://{registry}/token?service={registry}&scope=repository:{name}:pull", login)
    if status != 200:
        if credentials and status not in {401, 403, 404}:
            # Not knowing is different from the image not existing: do not go on to build over it.
            raise ReleaseError(f"{registry} could not say whether {image}:{version} exists (HTTP {status})")
        raise _not_public(image, version)
    token = json.loads(body).get("token", "")
    auth = {"Authorization": f"Bearer {token}"}

    def get_json(reference: str, accept: tuple[str, ...], kind: str = "manifests") -> dict[str, Any]:
        status, body = fetch(
            f"https://{registry}/v2/{name}/{kind}/{reference}", {**auth, "Accept": ", ".join(accept)}
        )
        if status in {401, 403, 404}:
            raise _not_public(image, version)
        if status != 200:
            raise ReleaseError(f"{registry} answered HTTP {status} for {name} {kind}/{reference}")
        parsed: dict[str, Any] = json.loads(body)
        return parsed

    index = get_json(version, _INDEX_TYPES + _MANIFEST_TYPES)
    if not isinstance(index.get("manifests"), list):
        raise ReleaseError(
            f"{image}:{version} is a single-architecture image, not a multi-architecture manifest"
        )
    platforms: dict[str, dict[str, str]] = {}
    for entry in index["manifests"]:
        platform = entry.get("platform") or {}
        key = f"{platform.get('os')}/{platform.get('architecture')}"
        if key not in REQUIRED_PLATFORMS.values():
            continue  # attestations and other entries are not runnable images
        manifest = get_json(entry["digest"], _MANIFEST_TYPES)
        config = get_json(manifest["config"]["digest"], ("application/json",), kind="blobs")
        if config.get("architecture") != platform.get("architecture"):
            raise ReleaseError(
                f"{image}:{version} lists {key} but that image is built for {config.get('architecture')}"
            )
        platforms[key] = dict((config.get("config") or {}).get("Labels") or {})
    return platforms


def check_image(image: str, version: str, revision: str | None = None, fetch: Fetch | None = None) -> None:
    """The image Home Assistant would pull for `version` exists for every architecture the app declares."""
    platforms = inspect_image(image, version, fetch)
    missing = [
        f"{arch} ({platform})" for arch, platform in REQUIRED_PLATFORMS.items() if platform not in platforms
    ]
    if missing:
        raise ReleaseError(f"{image}:{version} has no image for: {', '.join(missing)}")
    architectures = {platform: arch for arch, platform in REQUIRED_PLATFORMS.items()}
    for platform, labels in platforms.items():
        if labels.get("io.hass.arch") != architectures[platform]:
            found = labels.get("io.hass.arch")
            raise ReleaseError(
                f"{image}:{version} ({platform}) is labelled for {found}, not {architectures[platform]}"
            )
        if labels.get("io.hass.version") != version:
            found = labels.get("io.hass.version")
            raise ReleaseError(f"{image}:{version} ({platform}) was built as version {found}, not {version}")
        built_from = labels.get(_REVISION_LABEL)
        if revision and built_from != revision:
            raise ReleaseError(
                f"{image}:{version} ({platform}) was built from commit {built_from}, "
                f"but this release is {revision}. "
                "A published version is never replaced: release a new version instead."
            )


def resolve(
    image: str,
    version: str,
    revision: str,
    fetch: Fetch | None = None,
    credentials: tuple[str, str] | None = None,
) -> tuple[str, bool]:
    """The version to publish `revision` under, and whether its image is already on the registry.

    A version whose image was built from this commit is being finished, not rebuilt. A version
    whose image was built from another commit is taken: an earlier release stopped after its
    build, and a published image is never replaced, so the next patch version is used instead.
    """
    for _ in range(50):
        try:
            platforms = inspect_image(image, version, fetch, credentials)
        except ImageUnavailable:
            return version, False
        if {labels.get(_REVISION_LABEL) for labels in platforms.values()} == {revision}:
            return version, True
        version = bump(version, "patch")
    raise ReleaseError(f"could not find an unused version of {image}")


# ---------------------------------------------------------------------- command line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    planner = commands.add_parser("plan", help="decide whether and as which version to release a commit")
    planner.add_argument("--sha", default="HEAD")
    planner.add_argument("--bump", default="auto", choices=("auto", *BUMPS))
    resolver = commands.add_parser("resolve", help="skip versions whose image another commit already built")
    stamper = commands.add_parser("stamp", help="write the version and its changelog section to the source")
    stamper.add_argument("version")
    stamper.add_argument("--sha", default="HEAD", help="the commit being released, for the changelog")
    check = commands.add_parser("check-image", help="check the published image anonymously")
    for command in (resolver, check):
        command.add_argument("--image", required=True)
        command.add_argument("--version", required=True)
    resolver.add_argument("--revision", required=True)
    check.add_argument("--revision")
    commands.add_parser("set-version", help="write the published version to config.yaml").add_argument(
        "version"
    )
    commands.add_parser("notes", help="print the changelog section for a version").add_argument("version")
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "plan":
            for key, value in plan(arguments.sha, arguments.bump).items():
                print(f"{key}={value}")
        elif arguments.command == "resolve":
            # Credentials come from the environment so that they never appear in a command line.
            user, token = os.environ.get("REGISTRY_USER"), os.environ.get("REGISTRY_TOKEN")
            version, exists = resolve(
                arguments.image,
                arguments.version,
                arguments.revision,
                credentials=(user, token) if user and token else None,
            )
            print(f"version={version}")
            print(f"exists={'true' if exists else 'false'}")
        elif arguments.command == "stamp":
            stamp(arguments.version, commits_to_release(last_release(), arguments.sha))
            print(f"source stamped as {arguments.version}")
        elif arguments.command == "check-image":
            check_image(arguments.image, arguments.version, arguments.revision)
            print(
                f"{arguments.image}:{arguments.version} is public and complete "
                f"for {', '.join(REQUIRED_PLATFORMS)}"
            )
        elif arguments.command == "set-version":
            changed = set_version(arguments.version)
            print(f"published version {'set to' if changed else 'is already'} {arguments.version}")
        else:
            print(changelog_section(arguments.version))
    except ReleaseError as error:
        print(f"::error::{str(error).splitlines()[0]}", file=sys.stderr)
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
