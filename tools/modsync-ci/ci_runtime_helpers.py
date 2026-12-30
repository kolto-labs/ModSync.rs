#!/usr/bin/env python3
"""Shared stdlib-only runtime helpers for Wine/Xvfb runner flags, OCR path stripping, and archive naming."""

import os
from pathlib import Path
import re
import shutil
import unicodedata


EXECUTE_RUNNER_PATHS = (
    "execute_request_dir",
    "execute_xvfb",
    "execute_wine",
    "execute_wineserver",
    "execute_wine_prefix",
)
EXECUTE_RUNNER_DIR_FIELDS = frozenset({"execute_request_dir", "execute_wine_prefix"})
EXECUTE_RUNNER_PROGRAMS = ("Xvfb", "wine", "wineserver")

_OCR_COLON_SEPARATOR = re.compile(r":\s+")
_OCR_PATH_PREFIX_PATTERN = re.compile(
    r"/|\\\\|\.\s*modsync|(?:^|\s)[A-Za-z]\s*:", re.IGNORECASE
)

ALIAS_UNSAFE_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")
ARCHIVE_EXTENSION_PATTERN = re.compile(r"\.(zip|7z|rar)$", re.I)
LOOSE_EXTENSION_KIND = "file"
LOOSE_SUFFIX_PATTERN = re.compile(r"\.[A-Za-z0-9]{1,8}$")
WINDOWS_RESERVED_DEVICE_NAMES = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(prefix + str(number) for prefix in ("COM", "LPT") for number in range(1, 10)),
})


def format_execute_runner_arguments(paths):
    """Render the canonical five-flag Wine/Xvfb runner CLI argument list."""
    return [
        argument
        for name in EXECUTE_RUNNER_PATHS
        for argument in ("--" + name.replace("_", "-"), str(paths[name]))
    ]


def validate_execute_runner_arguments(args, *, error_cls=ValueError):
    """Validate explicitly supplied runner paths without creating or changing anything."""
    supplied = {name: getattr(args, name, None) for name in EXECUTE_RUNNER_PATHS}
    if not any(value is not None for value in supplied.values()):
        return []
    if any(value is None for value in supplied.values()):
        raise error_cls("execute_runner_requires_all_five_paths")
    paths = {}
    for name, value in supplied.items():
        raw = Path(value).absolute()
        if ".." in raw.parts or any(path.is_symlink() for path in (raw, *raw.parents)):
            raise error_cls("execute_runner_symlink_or_noncanonical_path_" + name)
        path = raw.resolve(strict=True)
        if name in EXECUTE_RUNNER_DIR_FIELDS:
            if not path.is_dir():
                raise error_cls("execute_runner_directory_required_" + name)
        elif not path.is_file() or not os.access(path, os.X_OK):
            raise error_cls("execute_runner_executable_required_" + name)
        paths[name] = path
    request, prefix = paths["execute_request_dir"], paths["execute_wine_prefix"]
    if prefix == request or not prefix.is_relative_to(request):
        raise error_cls("execute_wine_prefix_must_be_proper_child_of_request_directory")
    roots = (args.game_dir.resolve(strict=True), args.archives.resolve(strict=True))
    for name, path in paths.items():
        if any(path.is_relative_to(root) or root.is_relative_to(path) for root in roots):
            raise error_cls("execute_runner_overlaps_game_or_archives_" + name)
    return format_execute_runner_arguments(paths)


def provision_execute_runner_arguments(
    private,
    components,
    report,
    *,
    force=False,
    which=shutil.which,
    error_cls=ValueError,
):
    """Create one private execution prefix without changing the native Patcher backend."""
    vendors = [
        component
        for component in components
        if component.get("VendorInstallerBinding")
    ]
    if not vendors and not force:
        return []
    programs = {name: which(name) for name in EXECUTE_RUNNER_PROGRAMS}
    if not all(programs.values()):
        raise error_cls("reviewed_vendor_requires_installed_wine_and_xvfb")
    programs = {
        name: str(Path(path).resolve(strict=True))
        for name, path in programs.items()
    }
    requests = Path(private) / "windows-execute"
    requests.mkdir(mode=0o700)
    prefix = requests / "wine-prefix"
    prefix.mkdir(mode=0o700)
    report["windows_execute_runner"] = {
        "backend": "Wine/Xvfb",
        "configured": True,
        "components": [component["Guid"] for component in vendors],
    }
    return format_execute_runner_arguments({
        "execute_request_dir": requests,
        "execute_xvfb": programs["Xvfb"],
        "execute_wine": programs["wine"],
        "execute_wineserver": programs["wineserver"],
        "execute_wine_prefix": prefix,
    })


def strip_ocr_path_prefix(value):
    """Strip any OCR-read filesystem path prefix before the component name."""
    text = " ".join(str(value).split())
    component = text
    for separator in _OCR_COLON_SEPARATOR.finditer(text):
        prefix = text[:separator.start()]
        if _OCR_PATH_PREFIX_PATTERN.search(prefix):
            candidate = text[separator.end():].strip()
            if candidate:
                component = candidate
    return component


def is_safe_archive_name(name):
    """Return True when name is a single safe archive filename component."""
    return (
        isinstance(name, str)
        and name == name.strip()
        and name not in ("", ".", "..")
        and len(name) <= 255
        and not ALIAS_UNSAFE_NAME.search(name)
    )


def sanitize_archive_name(
    value,
    extension,
    *,
    loose_kind=LOOSE_EXTENSION_KIND,
    archive_pattern=ARCHIVE_EXTENSION_PATTERN,
    loose_suffix_pattern=LOOSE_SUFFIX_PATTERN,
):
    """Normalize and validate an archive or loose filename for the cache, or return None."""
    if not isinstance(value, str):
        return None
    loose = extension == loose_kind
    name = unicodedata.normalize("NFC", value).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(
        character if character.isalnum() or character in " ._-()[]+" else "_"
        for character in name
    ).strip(" .")
    if not name or len(name.encode("utf-8")) > 240:
        return None
    if loose and (archive_pattern.search(name) or not loose_suffix_pattern.search(name)):
        return None
    if not loose and not archive_pattern.search(name):
        return None
    stem, suffix = name.rsplit(".", 1)
    if not stem.strip(" ._") or (not loose and suffix.lower() != extension):
        return None
    if stem.split(".", 1)[0].upper() in WINDOWS_RESERVED_DEVICE_NAMES:
        name = "_" + name
    return name
