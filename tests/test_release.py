"""The release rules in scripts/ha_release.py and the development packaging script."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

import recipe_library

ROOT = Path(__file__).parent.parent
IMAGE = "ghcr.io/pheufr/recipe-library"
REVISION = "0123456789abcdef0123456789abcdef01234567"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


release = load("ha_release")
packaging = load("package_ha_app")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """The files the release rules read, as they are before anything has ever been released.

    Releases rewrite the real ones, so only the shape of the real app configuration is borrowed:
    these tests must pass whatever version this repository has reached.
    """
    (tmp_path / "recipe_library").mkdir()
    (tmp_path / "src/recipe_library").mkdir(parents=True)
    config = (ROOT / "recipe_library/config.yaml").read_text()
    config, replaced = re.subn(r"^version: .*$", 'version: "0.0.0"', config, flags=re.MULTILINE)
    assert replaced == 1
    (tmp_path / "recipe_library/config.yaml").write_text(config)
    (tmp_path / "recipe_library/CHANGELOG.md").write_text("# Changelog\n\n## 1.0.0\n\n- The first release.\n")
    set_source_version(tmp_path, "1.0.0")
    return tmp_path


def set_source_version(repo: Path, version: str) -> None:
    (repo / "src/recipe_library/__init__.py").write_text(f'__version__ = "{version}"\n')


# The throwaway repositories must behave the same on every machine, whatever its own git settings.
GIT_ENVIRONMENT = {
    **{name: value for name, value in os.environ.items() if not name.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def git(repo: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    return subprocess.run(
        ["git", *identity, *arguments],
        cwd=repo,
        env=GIT_ENVIRONMENT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, message: str, path: str = "src/recipe_library/feature.py") -> str:
    """A commit that changes `path`, which by default is part of the app."""
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{message}\n{target.read_text() if target.exists() else ''}")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "--message", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def history(repo: Path) -> Path:
    """The same files as a git repository with one commit, as a fresh clone of the project would be."""
    git(repo, "init", "--quiet", "--initial-branch", "master")
    shutil.copytree(ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "--message", "Build the app")
    return repo


def released(repo: Path, version: str) -> None:
    """What the workflow leaves behind after releasing `version`."""
    release.stamp(version, [], repo)
    release.set_version(version, repo)
    git(repo, "commit", "--quiet", "--all", "--message", f"chore(release): v{version} [skip ci]")
    git(repo, "tag", f"v{version}")


# ---------------------------------------------------------------------- what is released, as which version


def test_the_first_release_uses_the_version_in_the_source(history: Path) -> None:
    assert release.plan("HEAD", "auto", history) == {
        "release": "true",
        "version": "1.0.0",
        "image": IMAGE,
        "previous": "",
        "reason": "1 commit(s) change the app since the start of the repository",
    }


def test_this_repository_is_released_under_its_own_source_version_or_the_next_one() -> None:
    plan = release.plan()
    if plan["release"] == "true":
        assert release.parse_version(plan["version"]) >= release.parse_version(recipe_library.__version__)


@pytest.mark.parametrize(
    ("messages", "requested", "expected"),
    [
        (["Fix the shopping list"], "auto", "1.0.1"),
        (["Add nutrition panel #minor"], "auto", "1.1.0"),
        (["Add nutrition panel #MINOR", "Fix a typo"], "auto", "1.1.0"),
        (["New storage layout\n\nNeeds a migration. #major", "Also #minor"], "auto", "2.0.0"),
        (["Fix #minority report and the#major typo in issue ##minor"], "auto", "1.0.1"),
        (["Fix the shopping list #major"], "patch", "1.0.1"),
        (["Fix the shopping list"], "minor", "1.1.0"),
    ],
)
def test_later_releases_step_from_the_last_one_by_what_the_commits_ask_for(
    history: Path, messages: list[str], requested: str, expected: str
) -> None:
    released(history, "1.0.0")
    for message in messages:
        commit(history, message)
    assert release.plan("HEAD", requested, history)["version"] == expected


def test_a_version_raised_by_hand_is_used_as_it_is(history: Path) -> None:
    released(history, "1.0.0")
    set_source_version(history, "1.5.0")
    commit(history, "Prepare 1.5 #major")
    assert release.plan("HEAD", "auto", history)["version"] == "1.5.0"


@pytest.mark.parametrize(
    ("path", "releases"),
    [
        ("src/recipe_library/feature.py", True),
        ("schema/recipe.schema.json", True),
        ("recipe_library/DOCS.md", True),
        ("requirements.txt", True),
        ("docs/ARCHITECTURE.md", False),
        ("tests/test_feature.py", False),
        ("README.md", False),
        (".github/workflows/release.yml", False),
        ("recipe_library/CHANGELOG.md", False),
    ],
)
def test_only_changes_to_the_app_are_released(history: Path, path: str, releases: bool) -> None:
    released(history, "1.0.0")
    commit(history, "Change something", path)
    plan = release.plan("HEAD", "auto", history)
    assert plan["release"] == ("true" if releases else "false")
    if not releases:
        assert plan["reason"] == "nothing in the app has changed since v1.0.0" and "version" not in plan


def test_a_finished_release_leaves_nothing_to_release(history: Path) -> None:
    before = git(history, "rev-parse", "HEAD")
    released(history, "1.0.0")
    assert release.plan("HEAD", "auto", history)["release"] == "false"
    assert release.plan(before, "auto", history)["release"] == "false", "re-running the old run does nothing"


def test_release_versions_must_look_like_versions(history: Path) -> None:
    set_source_version(history, "1.0.0-rc1")
    git(history, "commit", "--quiet", "--all", "--message", "Try a pre-release")
    with pytest.raises(release.ReleaseError, match=r"MAJOR\.MINOR\.PATCH"):
        release.plan("HEAD", "auto", history)
    with pytest.raises(release.ReleaseError, match="not one of patch, minor, major"):
        release.bump("1.0.0", "huge")


# ---------------------------------------------------------------------- the version written into the source


def test_stamping_uses_notes_written_by_hand_before_commit_subjects(repo: Path) -> None:
    changelog = repo / "recipe_library/CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\nIntro.\n\n## Unreleased\n\n- Written by a person.\n\n## 1.0.0\n\n- First.\n"
    )
    set_source_version(repo, "1.0.0")

    release.stamp("1.0.1", ["A commit subject"], repo)
    assert release.source_version(repo) == "1.0.1"
    assert release.changelog_section("1.0.1", repo) == "- Written by a person."
    assert "Unreleased" not in changelog.read_text() and "A commit subject" not in changelog.read_text()

    release.stamp("1.1.0", ["Add a thing", "Add a thing", "Fix\n a   thing"], repo)
    assert release.changelog_section("1.1.0", repo) == "- Add a thing\n- Fix a thing"
    assert changelog.read_text().index("## 1.1.0") < changelog.read_text().index("## 1.0.1"), "newest first"
    assert changelog.read_text().startswith("# Changelog\n\nIntro.\n\n## 1.1.0\n")

    release.stamp("1.1.1", [], repo)
    assert release.changelog_section("1.1.1", repo) == "- Maintenance release."

    once = changelog.read_text()
    release.stamp("1.1.1", ["Ignored on a re-run"], repo)
    assert changelog.read_text() == once


def test_stamping_never_lowers_a_version_the_branch_has_moved_past(repo: Path) -> None:
    set_source_version(repo, "2.0.0")
    release.stamp("1.0.1", ["Fix"], repo)
    assert release.source_version(repo) == "2.0.0"
    assert release.changelog_section("1.0.1", repo) == "- Fix"


def test_this_repository_still_passes_its_own_checks_once_it_has_been_released(tmp_path: Path) -> None:
    """The release commit is pushed without a pull request, so what it leaves behind is checked here."""
    for relative in ("recipe_library", "src/recipe_library/__init__.py"):
        source, target = ROOT / relative, tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target) if source.is_dir() else shutil.copy2(source, target)
    following = release.bump(
        max(release.source_version(), release.published_version(), key=release.parse_version), "minor"
    )

    release.stamp(following, ["Add a thing"], tmp_path)
    release.set_version(following, tmp_path)

    assert release.source_version(tmp_path) == release.published_version(tmp_path) == following
    assert release.changelog_section(following, tmp_path)
    assert release.image_name(tmp_path) == IMAGE
    before = yaml.safe_load((ROOT / "recipe_library/config.yaml").read_text())
    after = yaml.safe_load((tmp_path / "recipe_library/config.yaml").read_text())
    assert {**before, "version": following} == after, (
        "nothing but the version changes in the app configuration"
    )


# ---------------------------------------------------------------------- the workflow's own git steps


def workflow_step(name: str) -> str:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    return next(step["run"] for step in workflow["jobs"]["publish"]["steps"] if step.get("name") == name)


def run_step(clone: Path, name: str, version: str, sha: str, release_commit: str = "") -> dict[str, str]:
    """Run one of the release workflow's shell steps exactly as written, in `clone`."""
    output = clone.parent / "github_output"
    output.write_text("")
    environment = {
        **GIT_ENVIRONMENT,
        "VERSION": version,
        "GITHUB_SHA": sha,
        "DEFAULT_BRANCH": "master",
        "GITHUB_OUTPUT": str(output),
        "RELEASE_COMMIT": release_commit,
    }
    script = (
        workflow_step(name).replace("python scripts/", f"{sys.executable} scripts/").replace("sleep 5", ":")
    )
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],
        cwd=clone,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def publish(clone: Path, version: str, sha: str) -> str:
    """The end of the release workflow: commit the version, then tag it. Returns the tagged commit."""
    git(clone, "checkout", "--quiet", "--detach", sha)
    release.stamp(version, release.commits_to_release(release.last_release(clone), sha, clone), clone)
    commit_sha = run_step(clone, "Commit the version, which offers it to Home Assistant", version, sha)["sha"]
    run_step(clone, "Tag the release", version, sha, commit_sha)
    return commit_sha


@pytest.fixture
def origin(history: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`history` pushed to a remote, as GitHub is to the workflow's checkout."""
    remote = tmp_path_factory.mktemp("origin") / "origin.git"
    git(history, "clone", "--quiet", "--bare", ".", str(remote))
    git(history, "remote", "add", "origin", str(remote))
    git(history, "fetch", "--quiet", "origin")
    return remote


def published_on(origin: Path, ref: str = "master") -> str:
    config = git(origin, "show", f"{ref}:recipe_library/config.yaml")
    return str(yaml.safe_load(config)["version"])


def test_the_workflow_commits_the_version_on_the_built_commit_and_tags_it(
    history: Path, origin: Path
) -> None:
    built = git(history, "rev-parse", "HEAD")
    tagged = publish(history, "1.0.0", built)

    assert git(origin, "rev-parse", "master") == tagged == git(origin, "rev-parse", "v1.0.0")
    assert git(origin, "rev-parse", "master~1") == built
    assert git(origin, "log", "-1", "--format=%s%n%an", "master").splitlines() == [
        "chore(release): v1.0.0 [skip ci]",
        "github-actions[bot]",
    ]
    assert git(origin, "diff", "--name-only", built, "master").splitlines() == ["recipe_library/config.yaml"]
    assert published_on(origin) == "1.0.0"
    git(history, "fetch", "--quiet", "--tags", "origin")
    assert release.plan("origin/master", "auto", history)["release"] == "false"

    # Re-running the finished release changes nothing.
    publish(history, "1.0.0", built)
    assert git(origin, "rev-parse", "master") == tagged == git(origin, "rev-parse", "v1.0.0")


def test_a_push_during_a_release_is_kept_and_released_next(
    history: Path, origin: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    built = git(history, "rev-parse", "HEAD")
    other = tmp_path_factory.mktemp("other") / "clone"
    git(history, "clone", "--quiet", str(origin), str(other))
    pushed_meanwhile = commit(other, "Add a feature while the release is building")
    git(other, "push", "--quiet", "origin", "master")

    tagged = publish(history, "1.0.0", built)

    assert git(origin, "rev-parse", "master~1") == pushed_meanwhile, "the other push is not lost"
    assert published_on(origin) == "1.0.0"
    assert git(origin, "rev-parse", "v1.0.0") == tagged and git(origin, "rev-parse", "v1.0.0~1") == built
    assert not git(origin, "diff", "--name-only", "v1.0.0", built, "--", "src/recipe_library/feature.py"), (
        "the tag is exactly what the image was built from"
    )

    git(history, "fetch", "--quiet", "--tags", "origin")
    plan = release.plan(pushed_meanwhile, "auto", history)
    assert (plan["release"], plan["version"]) == ("true", "1.0.1")
    publish(history, "1.0.1", pushed_meanwhile)
    assert published_on(origin) == "1.0.1"
    changelog = git(origin, "show", "master:recipe_library/CHANGELOG.md")
    assert "## 1.0.1\n\n- Add a feature while the release is building\n" in changelog
    assert "- The first release." in changelog
    git(history, "fetch", "--quiet", "--tags", "origin")
    assert release.plan("origin/master", "auto", history)["release"] == "false"


def test_checks_run_once_per_push_and_before_anything_is_published() -> None:
    workflows = ROOT / ".github/workflows"
    release_workflow = yaml.safe_load((workflows / "release.yml").read_text())
    ci = yaml.safe_load((workflows / "ci.yml").read_text())
    # PyYAML reads the key `on` as the boolean True.
    assert release_workflow[True]["push"] == {"branches": ["master"]}
    assert "push" not in ci[True] and "workflow_call" in ci[True]
    jobs = release_workflow["jobs"]
    assert jobs["checks"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["publish"]["needs"] == ["plan", "checks"]
    assert release_workflow["permissions"] == {"contents": "read"}
    assert jobs["publish"]["permissions"] == {"contents": "write", "packages": "write"}
    assert release_workflow["defaults"]["run"]["shell"] == "bash", (
        "pipefail: a failed rule must fail the step"
    )
    text = (workflows / "release.yml").read_text()
    assert "head_commit" not in text, "commit messages are read from git, never pasted into a shell script"


@pytest.mark.parametrize(
    "image",
    [
        "ghcr.io/pheufr/recipe-library:latest",
        "ghcr.io/Pheufr/recipe-library",
        "ghcr.io/pheufr/{arch}-recipe-library",
        "docker.io/library/nginx",
    ],
)
def test_the_image_reference_must_be_an_untagged_ghcr_name(repo: Path, image: str) -> None:
    config = repo / "recipe_library/config.yaml"
    config.write_text(config.read_text().replace(f"image: {IMAGE}", f"image: {image}"))
    with pytest.raises(release.ReleaseError, match="no tag"):
        release.image_name(repo)


# ---------------------------------------------------------------------- offering a version to Home Assistant


def test_set_version_changes_only_the_version_line_and_only_forwards(repo: Path) -> None:
    config = repo / "recipe_library/config.yaml"
    before = config.read_text()
    assert release.set_version("1.2.3", repo) is True
    after = config.read_text()
    changed = [
        (old, new) for old, new in zip(before.splitlines(), after.splitlines(), strict=True) if old != new
    ]
    assert changed == [('version: "0.0.0"', 'version: "1.2.3"')]
    assert yaml.safe_load(after)["version"] == "1.2.3" and yaml.safe_load(after)["image"] == IMAGE

    assert release.set_version("1.2.3", repo) is False, "re-running a release changes nothing"
    with pytest.raises(release.ReleaseError, match="backwards"):
        release.set_version("1.2.2", repo)
    with pytest.raises(release.ReleaseError, match=r"MAJOR\.MINOR\.PATCH"):
        release.set_version("latest", repo)
    assert release.published_version(repo) == "1.2.3"


# ---------------------------------------------------------------------- the published image


class Registry:
    """A stand-in container registry, answering as GHCR does for an anonymous client."""

    def __init__(
        self,
        *,
        public: bool = True,
        platforms=("amd64", "arm64"),
        version: str = "1.2.3",
        revision: str = REVISION,
        single: bool = False,
    ) -> None:
        self.public = public
        self.requests: list[tuple[str, dict[str, str]]] = []
        names = {"amd64": "amd64", "arm64": "aarch64"}
        self.documents: dict[str, dict] = {}
        manifests = []
        for arch in platforms:
            labels = {
                "io.hass.version": version,
                "io.hass.arch": names[arch],
                "org.opencontainers.image.revision": revision,
            }
            self.documents[f"blobs/sha256:config-{arch}"] = {
                "architecture": arch,
                "config": {"Labels": labels},
            }
            self.documents[f"manifests/sha256:image-{arch}"] = {"config": {"digest": f"sha256:config-{arch}"}}
            manifests.append(
                {"digest": f"sha256:image-{arch}", "platform": {"os": "linux", "architecture": arch}}
            )
        # Build attestations appear in real indexes as entries for an "unknown" platform.
        manifests.append(
            {"digest": "sha256:attestation", "platform": {"os": "unknown", "architecture": "unknown"}}
        )
        self.documents["manifests/1.2.3"] = (
            {"config": {"digest": "sha256:config-amd64"}} if single else {"manifests": manifests}
        )

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        self.requests.append((url, headers))
        if "/token?" in url:
            return (200, b'{"token": "anonymous"}') if self.public else (401, b"{}")
        document = self.documents.get(url.split("/v2/pheufr/recipe-library/", 1)[1])
        if headers.get("Authorization") != "Bearer anonymous" or document is None:
            return 404, b"{}"
        return 200, json.dumps(document).encode()


def test_a_complete_public_image_passes_and_is_read_without_credentials() -> None:
    registry = Registry()
    release.check_image(IMAGE, "1.2.3", REVISION, fetch=registry)
    token_request = registry.requests[0]
    assert token_request == (
        "https://ghcr.io/token?service=ghcr.io&scope=repository:pheufr/recipe-library:pull",
        {},
    )
    assert {
        platform: labels["io.hass.arch"]
        for platform, labels in release.inspect_image(IMAGE, "1.2.3", registry).items()
    } == {
        "linux/amd64": "amd64",
        "linux/arm64": "aarch64",
    }


@pytest.mark.parametrize(
    ("registry", "version", "message"),
    [
        (Registry(public=False), "1.2.3", "cannot be pulled without credentials"),
        (Registry(), "9.9.9", "cannot be pulled without credentials"),
        (Registry(platforms=("amd64",)), "1.2.3", r"no image for: aarch64 \(linux/arm64\)"),
        (Registry(platforms=("arm64",)), "1.2.3", r"no image for: amd64 \(linux/amd64\)"),
        (Registry(single=True), "1.2.3", "single-architecture image"),
        (Registry(version="1.2.2"), "1.2.3", "was built as version 1.2.2, not 1.2.3"),
        (Registry(revision="f" * 40), "1.2.3", "A published version is never replaced"),
    ],
)
def test_an_image_home_assistant_could_not_use_stops_the_release(
    registry: Registry, version: str, message: str
) -> None:
    with pytest.raises(release.ReleaseError, match=message):
        release.check_image(IMAGE, version, REVISION, fetch=registry)


def test_a_version_is_finished_by_the_commit_that_built_it_and_skipped_by_any_other() -> None:
    registry = Registry()
    assert release.resolve(IMAGE, "1.2.3", REVISION, fetch=registry) == ("1.2.3", True), "never rebuilt"
    assert release.resolve(IMAGE, "1.2.3", "f" * 40, fetch=registry) == ("1.2.4", False), "never replaced"
    assert release.resolve(IMAGE, "2.0.0", REVISION, fetch=registry) == ("2.0.0", False)


def test_the_workflow_looks_for_existing_images_with_its_own_credentials() -> None:
    registry = Registry()
    release.resolve(IMAGE, "1.2.3", REVISION, fetch=registry, credentials=("octocat", "s3cret"))
    assert registry.requests[0][1] == {"Authorization": "Basic b2N0b2NhdDpzM2NyZXQ="}
    assert all("s3cret" not in url for url, _ in registry.requests)

    # A package the registry will not show, for instance because it does not exist yet, is not in the way.
    private = Registry(public=False)
    assert release.resolve(IMAGE, "1.2.3", REVISION, fetch=private, credentials=("octocat", "s3cret")) == (
        "1.2.3",
        False,
    )
    with pytest.raises(release.ReleaseError, match="could not say whether"):
        release.resolve(
            IMAGE, "1.2.3", REVISION, fetch=lambda url, headers: (503, b""), credentials=("octocat", "s3cret")
        )


def test_a_private_package_explains_the_one_manual_step(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release, "http_fetch", Registry(public=False))
    assert release.main(["check-image", "--image", IMAGE, "--version", "1.2.3"]) == 1
    message = capsys.readouterr().err
    assert "::error::" in message and "Change visibility -> Public" in message
    assert "has NOT been published" in message


# ---------------------------------------------------------------------- development packaging


def test_development_package_is_self_contained_and_builds_locally(tmp_path: Path) -> None:
    output = packaging.package(tmp_path / "recipe_library")
    config = yaml.safe_load((output / "config.yaml").read_text())
    published = yaml.safe_load((ROOT / "recipe_library/config.yaml").read_text())

    assert "image" not in config, "without an image reference Home Assistant builds the folder itself"
    assert config["version"] == recipe_library.__version__
    assert config["name"] == "Recipe Library (development build)"
    assert {k: v for k, v in config.items() if k not in {"version", "name"}} == {
        k: v for k, v in published.items() if k not in {"version", "name", "image"}
    }, "a development build differs from the published app in nothing else"

    dockerfile = (output / "Dockerfile").read_text()
    assert "ARG APP_DIR=.\n" in dockerfile
    for copied in (
        "pyproject.toml",
        "README.md",
        "requirements.txt",
        "requirements-build.txt",
        "run.sh",
        "apparmor.txt",
    ):
        assert (output / copied).is_file(), copied
    assert (output / "src/recipe_library/main.py").is_file() and (
        output / "schema/recipe.schema.json"
    ).is_file()
    assert [p.name for p in output.rglob("config.y*ml")] == ["config.yaml"], (
        "no second app for Supervisor to find"
    )
    assert not list(output.rglob("__pycache__"))
