"""Read and write UTF-8 JSON Lines without platform-dependent encodings."""

import json
from collections.abc import Sequence
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Any

from smartnotice.schemas import Notice


def text_sha256(notice: Notice) -> str:
    """Return the SHA-256 digest of a notice's exact UTF-8 prepared text."""
    return sha256(notice.text.encode("utf-8")).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read records and report the line containing invalid JSON."""
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: invalid JSON") from exc
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]], *, exclusive: bool = False) -> None:
    """Write UTF-8 records and create parent directories.

    With exclusive=True, raise FileExistsError instead of replacing an existing file.
    """
    content = "".join(json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("x" if exclusive else "w", encoding="utf-8")
    try:
        with stream:
            stream.write(content)
    except OSError:
        if exclusive:
            path.unlink(missing_ok=True)
        raise


def file_sha256(path: Path) -> str:
    """Return the SHA-256 hex digest of the original file bytes."""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify_file_hashes(
    root: Path, expected: object, names: Sequence[str], description: str
) -> dict[str, str]:
    """Return verified hashes for the selected paths or raise on a mismatch.

    Names are caller-selected paths relative to root. Extra manifest entries
    are ignored. Raise ValueError for a missing manifest or a checksum mismatch.
    """
    if not isinstance(expected, dict):
        raise ValueError(f"Missing {description} checksum manifest")
    hashes = {}
    for name in names:
        digest = file_sha256(root / name)
        if digest != expected.get(name):
            raise ValueError(f"{description} checksum mismatch for {name}")
        hashes[name] = digest
    return hashes
