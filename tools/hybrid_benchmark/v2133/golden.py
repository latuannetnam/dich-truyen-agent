"""Fingerprints for synthetic Reader-First parity artifacts."""

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any


def canonical_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def fingerprint(payload: Any) -> str:
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


def capture_bytes(
    raw: bytes, normalize: Callable[[bytes], bytes] | None = None
) -> dict[str, str]:
    """Keep the original digest for audit and compare the normalized digest."""
    raw_hash = hashlib.sha256(raw).hexdigest()
    return {
        "raw_sha256": raw_hash,
        "sha256": raw_hash
        if normalize is None
        else hashlib.sha256(normalize(raw)).hexdigest(),
    }


_ISO_TIMESTAMP = rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)?"


def normalize_qa_report(raw: bytes) -> bytes:
    """Replace the report generation time while retaining every other byte."""
    return re.sub(
        rb"""(?m)^(generated_at: ['"]?)""" + _ISO_TIMESTAMP + rb"""(?=['"]?\r?$)""",
        rb"\g<1><timestamp>",
        raw,
        count=1,
    )


def capture_epub_member(name: str, raw: bytes) -> dict[str, str]:
    """Capture member bytes with only the package's generated time normalized."""
    if name != "EPUB/package.opf":
        return capture_bytes(raw)

    def normalize_modified_time(content: bytes) -> bytes:
        return re.sub(
            rb'(<meta property="dcterms:modified">)' + _ISO_TIMESTAMP + rb"(</meta>)",
            rb"\g<1><timestamp>\g<2>",
            content,
            count=1,
        )

    return capture_bytes(raw, normalize_modified_time)


def comparison_hashes(capture: dict[str, Any]) -> dict[str, str]:
    """Fingerprint each field independently, preserving sequence order."""

    def comparable(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: comparable(item)
                for key, item in value.items()
                if key != "raw_sha256"
            }
        if isinstance(value, list):
            return [comparable(item) for item in value]
        return value

    return {key: fingerprint(comparable(value)) for key, value in capture.items()}
