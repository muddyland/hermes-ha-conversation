#!/usr/bin/env python3
"""Check the integration's metadata files without Home Assistant installed.

Stdlib only, so CI can run it on a bare Python image. It checks what hassfest
does not cover for a custom integration, or covers only with a full Home
Assistant checkout: hacs.json (read by the Marketplace), the brand icon, that
translations/en.json matches strings.json
key for key, and that the version in manifest.json agrees with CHANGELOG.md
and, on a tag pipeline, with the tag.

Usage:
    python scripts/validate.py                  # run every check
    python scripts/validate.py --print-version  # print manifest version
    python scripts/validate.py --release-notes  # print this version's CHANGELOG section

Exit status 0 when everything passes, 1 with one line per problem otherwise.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOMAIN = "hermes_conversation"
INTEGRATION = ROOT / "custom_components" / DOMAIN

IOT_CLASSES = {
    "assumed_state",
    "calculated",
    "cloud_polling",
    "cloud_push",
    "local_polling",
    "local_push",
}
INTEGRATION_TYPES = {"device", "entity", "hardware", "helper", "hub", "service", "system", "virtual"}
# Home Assistant parses versions with AwesomeVersion; plain dotted numbers with
# an optional pre-release suffix are what the Marketplace and the update check handle well.
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[.-]?(?:a|b|rc|dev)\d+)?$")
# Flow error and abort keys the config flow raises (see the spec in the README).
REQUIRED_ERRORS = {"invalid_auth", "cannot_connect", "unknown"}
REQUIRED_ABORTS = {"already_configured"}


def load_json(path: Path, problems: list[str]) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        problems.append(f"{rel(path)}: missing")
        return None
    except json.JSONDecodeError as err:
        problems.append(f"{rel(path)}: invalid JSON ({err})")
        return None
    if not isinstance(data, dict):
        problems.append(f"{rel(path)}: top level must be an object")
        return None
    return data


def rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def check_manifest(problems: list[str]) -> dict | None:
    path = INTEGRATION / "manifest.json"
    manifest = load_json(path, problems)
    if manifest is None:
        return None
    where = rel(path)

    def expect(key: str, kind: type | tuple[type, ...], required: bool = True) -> object:
        if key not in manifest:
            if required:
                problems.append(f"{where}: missing key {key!r}")
            return None
        value = manifest[key]
        if not isinstance(value, kind):
            problems.append(f"{where}: {key!r} has the wrong type ({type(value).__name__})")
            return None
        return value

    if expect("domain", str) not in (None, DOMAIN):
        problems.append(f"{where}: domain must be {DOMAIN!r} to match the directory name")
    expect("name", str)
    version = expect("version", str)
    if isinstance(version, str) and not VERSION_RE.match(version):
        problems.append(f"{where}: version {version!r} is not like 1.2.3")
    for key in ("codeowners", "requirements", "dependencies"):
        value = expect(key, list)
        if isinstance(value, list) and not all(isinstance(item, str) for item in value):
            problems.append(f"{where}: {key!r} must be a list of strings")
    dependencies = manifest.get("dependencies")
    if isinstance(dependencies, list) and "conversation" not in dependencies:
        problems.append(f"{where}: dependencies must include 'conversation'")
    if expect("config_flow", bool) is False:
        problems.append(f"{where}: config_flow must be true")
    iot_class = expect("iot_class", str)
    if isinstance(iot_class, str) and iot_class not in IOT_CLASSES:
        problems.append(f"{where}: unknown iot_class {iot_class!r}")
    integration_type = expect("integration_type", str, required=False)
    if isinstance(integration_type, str) and integration_type not in INTEGRATION_TYPES:
        problems.append(f"{where}: unknown integration_type {integration_type!r}")
    for key in ("documentation", "issue_tracker"):
        url = expect(key, str, required=False)
        if isinstance(url, str) and not url.startswith("https://"):
            problems.append(f"{where}: {key!r} must be an https URL")
    return manifest


# What Home Assistant's Marketplace (the successor of HACS, in core since 2026.12) reads from hacs.json:
# REPOSITORY_MANIFEST_VALUES in homeassistant/components/marketplace/utils/validate.py. The file kept its name.
MARKETPLACE_BOOLEANS = {"content_in_root", "hide_default_branch", "zip_release"}
MARKETPLACE_STRINGS = {"filename", "hacs", "homeassistant", "name", "persistent_directory"}


def check_marketplace(problems: list[str]) -> None:
    path = ROOT / "hacs.json"
    manifest = load_json(path, problems)
    if manifest is None:
        return
    where = rel(path)
    if not isinstance(manifest.get("name"), str) or not manifest["name"]:
        problems.append(f"{where}: 'name' must be a non-empty string")
    ha_version = manifest.get("homeassistant")
    if ha_version is not None and not (isinstance(ha_version, str) and VERSION_RE.match(ha_version)):
        problems.append(f"{where}: 'homeassistant' must be a version string like 2026.12.0")
    for key in sorted(MARKETPLACE_BOOLEANS & set(manifest)):
        if not isinstance(manifest[key], bool):
            problems.append(f"{where}: {key!r} must be true or false")
    for key in sorted(MARKETPLACE_STRINGS & set(manifest)):
        if not isinstance(manifest[key], str):
            problems.append(f"{where}: {key!r} must be a string")
    for key in sorted(set(manifest) - MARKETPLACE_BOOLEANS - MARKETPLACE_STRINGS):
        problems.append(f"{where}: {key!r} is not read by the Marketplace; remove it")
    if manifest.get("zip_release") and not isinstance(manifest.get("filename"), str):
        problems.append(f"{where}: 'zip_release' needs a 'filename'")


def check_brand(problems: list[str]) -> None:
    """The icon Home Assistant serves for the integration: brand/icon.png, a square PNG."""
    path = INTEGRATION / "brand" / "icon.png"
    try:
        header = path.read_bytes()[:24]
    except OSError as err:
        problems.append(f"{rel(path)}: cannot read: {err}")
        return
    if header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        problems.append(f"{rel(path)}: not a PNG file")
        return
    width, height = int.from_bytes(header[16:20]), int.from_bytes(header[20:24])
    if width != height or width < 128:
        problems.append(f"{rel(path)}: must be square and at least 128 px, is {width}x{height}")


def key_paths(node: object, prefix: str = "") -> set[str]:
    if not isinstance(node, dict):
        return {prefix}
    paths: set[str] = set()
    for key, value in node.items():
        paths |= key_paths(value, f"{prefix}.{key}" if prefix else key)
    return paths


def leaf_strings(node: object) -> list[str]:
    if isinstance(node, dict):
        return [text for value in node.values() for text in leaf_strings(value)]
    return [node] if isinstance(node, str) else []


def check_strings(problems: list[str]) -> None:
    strings_path = INTEGRATION / "strings.json"
    en_path = INTEGRATION / "translations" / "en.json"
    strings = load_json(strings_path, problems)
    english = load_json(en_path, problems)
    if strings is None or english is None:
        return

    config = strings.get("config")
    if not isinstance(config, dict):
        problems.append(f"{rel(strings_path)}: missing 'config' section")
        return
    user_step = config.get("step", {}).get("user") if isinstance(config.get("step"), dict) else None
    if not isinstance(user_step, dict) or not isinstance(user_step.get("data"), dict):
        problems.append(f"{rel(strings_path)}: missing config.step.user.data")
    errors = config.get("error")
    if not isinstance(errors, dict):
        errors = {}
    for key in sorted(REQUIRED_ERRORS - set(errors)):
        problems.append(f"{rel(strings_path)}: missing config.error.{key}")
    aborts = config.get("abort")
    if not isinstance(aborts, dict):
        aborts = {}
    for key in sorted(REQUIRED_ABORTS - set(aborts)):
        problems.append(f"{rel(strings_path)}: missing config.abort.{key}")

    # Custom integrations ship translations/en.json as-is; strings.json is the
    # source it is generated from. Both must have the same keys, and en.json
    # cannot contain [%key:...%] references, because nothing resolves them
    # for a custom integration.
    only_strings = key_paths(strings) - key_paths(english)
    only_english = key_paths(english) - key_paths(strings)
    for path in sorted(only_strings):
        problems.append(f"{rel(en_path)}: missing {path} (present in strings.json)")
    for path in sorted(only_english):
        problems.append(f"{rel(en_path)}: extra {path} (not in strings.json)")
    for text in leaf_strings(english):
        if "[%key:" in text:
            problems.append(f"{rel(en_path)}: unresolved reference {text!r}")


def changelog_section(version: str) -> tuple[str | None, str]:
    """Return (heading, body) of the CHANGELOG section for version."""
    path = ROOT / "CHANGELOG.md"
    if not path.exists():
        return None, ""
    heading = None
    body: list[str] = []
    pattern = re.compile(rf"^##\s+\[?{re.escape(version)}\]?(?:\s|$)")
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            if heading is not None:
                break
            if pattern.match(line):
                heading = line
            continue
        if heading is not None:
            body.append(line)
    return heading, "\n".join(body).strip()


def check_version(manifest: dict, problems: list[str]) -> None:
    version = manifest.get("version")
    if not isinstance(version, str):
        return
    heading, _ = changelog_section(version)
    if heading is None:
        problems.append(f"CHANGELOG.md: no '## {version}' section for the manifest version")
    pyproject = ROOT / "pyproject.toml"
    try:
        project_version = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {}).get("version")
    except (OSError, tomllib.TOMLDecodeError) as err:
        problems.append(f"{rel(pyproject)}: cannot read: {err}")
    else:
        if project_version != version:
            problems.append(f"{rel(pyproject)}: version {project_version!r} does not match manifest {version!r}")
    tag = os.environ.get("CI_COMMIT_TAG", "")
    if tag:
        if tag.removeprefix("v") != version:
            problems.append(f"tag {tag!r} does not match manifest version {version!r}")
        if heading is not None and "unreleased" in heading.lower():
            problems.append(f"CHANGELOG.md: section for {version} is still marked Unreleased")


def main(argv: list[str]) -> int:
    problems: list[str] = []
    if "--print-version" in argv or "--release-notes" in argv:
        manifest = load_json(INTEGRATION / "manifest.json", problems)
        version = manifest.get("version") if manifest else None
        if not isinstance(version, str):
            print("\n".join(problems) or "manifest.json has no version", file=sys.stderr)
            return 1
        if "--print-version" in argv:
            print(version)
            return 0
        heading, body = changelog_section(version)
        if heading is None:
            print(f"CHANGELOG.md has no section for {version}", file=sys.stderr)
            return 1
        print(body or f"Release {version}.")
        return 0

    manifest = check_manifest(problems)
    check_marketplace(problems)
    check_brand(problems)
    check_strings(problems)
    if manifest is not None:
        check_version(manifest, problems)

    if problems:
        for problem in problems:
            print(f"FAIL {problem}")
        return 1
    version = manifest["version"] if manifest else ""
    print(f"OK {DOMAIN} {version}: manifest, hacs.json, brand icon, strings, changelog and pyproject version")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
