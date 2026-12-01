"""Line-ending-independent digests of text inputs that travel through Git."""

import hashlib
import json
from pathlib import Path


def lf_bytes(content: bytes) -> bytes:
    """Normalize CRLF line endings to LF without touching other bytes."""

    return content.replace(b"\r\n", b"\n")


def lf_sha256(path: Path) -> str:
    """Hash a file's content after CRLF to LF normalization."""

    return hashlib.sha256(lf_bytes(Path(path).read_bytes())).hexdigest()


# Deeper documents are refused on every Python version: before 3.14 the json
# module raised RecursionError far below this depth, 3.14 parses them.
MAX_JSON_DEPTH = 500


def _too_deep(document: object) -> bool:
    pending = [(document, 1)]
    while pending:
        value, depth = pending.pop()
        if isinstance(value, (dict, list)):
            if depth > MAX_JSON_DEPTH:
                return True
            children = value.values() if isinstance(value, dict) else value
            pending.extend((child, depth + 1) for child in children)
    return False


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    document: dict[str, object] = {}
    for name, value in pairs:
        if name in document:
            raise ValueError(f"duplicate JSON key: {name}")
        document[name] = value
    return document


def canonical_json_sha256(payload: bytes) -> str:
    """Hash the deterministic re-serialization of a JSON document."""

    try:
        document = json.loads(payload, object_pairs_hook=_unique_object)
        if _too_deep(document):
            raise ValueError(f"JSON nesting deeper than {MAX_JSON_DEPTH}")
        canonical = json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("JSON document cannot be canonicalized") from error
    return hashlib.sha256(canonical).hexdigest()
