"""Manifest-bound font projections shared by local history and clearance checks."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import io
import json
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from .name_check import check_bytes, check_text

MANIFEST = ".field/binaries.json"
LICENSES = {"OFL-1.1", "Apache-2.0", "MIT"}
FONT_SUFFIXES = {".woff2", ".woff", ".ttf", ".otf"}


class BinaryFailure(ValueError):
    def __init__(self, path: str, reason: str):
        self.path = path
        self.reason = reason
        super().__init__(f"{path}: {reason}")


def is_binary(path: str, body: bytes) -> bool:
    if Path(path).suffix.lower() in FONT_SUFFIXES | {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".zip",
        ".gz",
        ".tar",
        ".bin",
        ".ebcdic",
    }:
        return True
    if any(value < 32 and value not in (9, 10, 13) for value in body):
        return True
    try:
        body.decode("utf-8")
        return False
    except UnicodeError:
        return True


def relative_path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or PurePosixPath(value).is_absolute()
        or any(c in value for c in "\\%:\x00\n\r")
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise BinaryFailure(MANIFEST, "invalid path")
    return value


def manifest_entries(
    raw: bytes | None, read: Callable[[str], bytes], denylist: Path | None = None
) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if denylist is not None and not check_bytes(raw, denylist):
        raise BinaryFailure(MANIFEST, "content check failed")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for key, value in items:
            if key in values:
                raise BinaryFailure(MANIFEST, "duplicate manifest key")
            values[key] = value
        return values

    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
        if (
            set(document) != {"schema", "files"}
            or document["schema"] != "field.binaries.v1"
            or not isinstance(document["files"], list)
        ):
            raise BinaryFailure(MANIFEST, "invalid schema")
        entries = {}
        for entry in document["files"]:
            if not isinstance(entry, dict) or set(entry) != {
                "path",
                "sha256",
                "bytes",
                "kind",
                "license",
                "license_path",
                "source_url",
                "upstream_version",
            }:
                raise BinaryFailure(MANIFEST, "invalid entry")
            path = relative_path(entry["path"])
            if path in entries:
                raise BinaryFailure(path, "duplicate entry")
            if entry["kind"] != "font" or Path(path).suffix.lower() not in FONT_SUFFIXES:
                raise BinaryFailure(
                    path, "unsupported binary kind; only fonts have a reviewed projection"
                )
            if entry["license"] not in LICENSES:
                raise BinaryFailure(path, "disallowed license id")
            license_path = relative_path(entry["license_path"])
            try:
                license_text = read(license_path).decode("utf-8")
            except (OSError, ValueError, KeyError, UnicodeError) as error:
                raise BinaryFailure(path, "missing or invalid license file") from error
            if not license_text.strip():
                raise BinaryFailure(path, "empty license file")
            if (
                not isinstance(entry["sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
                or type(entry["bytes"]) is not int
                or entry["bytes"] <= 0
            ):
                raise BinaryFailure(path, "invalid digest or byte count")
            url = urlsplit(entry["source_url"])
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username
                or url.password
                or not isinstance(entry["upstream_version"], str)
                or not entry["upstream_version"].strip()
            ):
                raise BinaryFailure(path, "source URL and upstream version required")
            entries[path] = entry
        return entries
    except BinaryFailure:
        raise
    except (ValueError, TypeError, AttributeError, UnicodeError) as error:
        raise BinaryFailure(MANIFEST, "malformed manifest") from error


def font_projection(
    path: str, body: bytes, entry: dict[str, Any] | None, denylist: Path | None = None
) -> str:
    if entry is None:
        raise BinaryFailure(path, "missing manifest entry; binary kind is not cleared")
    if entry["bytes"] != len(body) or entry["sha256"] != hashlib.sha256(body).hexdigest():
        raise BinaryFailure(path, "sha256 or byte count changed")
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            ttfont = importlib.import_module("fontTools.ttLib").TTFont
            with ttfont(io.BytesIO(body), lazy=False, ignoreDecompileErrors=False) as font:
                if "name" not in font:
                    raise ValueError("missing name table")
                records = [str(record.toUnicode(errors="strict")) for record in font["name"].names]
        records = [text for text in records if text.strip()]
        if not records:
            raise ValueError("empty name table")
        projection = "\n".join(records)
        # Split camel-case and punctuation before checking the licensing wording.
        words = re.sub(r"([a-z])([A-Z])", r"\1 \2", unicodedata.normalize("NFKC", projection))
        words = "".join(
            c
            for c in unicodedata.normalize("NFKD", words)
            if not unicodedata.category(c).startswith("M")
        )
        words = re.sub(r"[^\w]+", " ", words).casefold()
        if re.search(r"\b(?:trial|demo|evaluation)\b|\b(?:not\s*for|non)\s*commercial\b", words):
            raise BinaryFailure(path, "font license wording is not permitted")
        if denylist is not None and not check_text(projection, denylist):
            raise BinaryFailure(path, "font name projection failed")
        return projection
    except BinaryFailure:
        raise
    except Exception as error:
        # Font parsers can raise decoding/struct/decompression/import errors; none clear a font.
        raise BinaryFailure(
            path, "font projection failed; pinned font tools are required"
        ) from error
