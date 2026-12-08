"""Stage a private Kaggle dataset with ViT5 code and the label-free parts of a split release.

The bundle holds train and validation (notices and annotations), test and domain-test
notices, the release record, assignments and checksums, plus the package source and the
ViT5 tools. Reference annotations for reserved parts are never copied. The tool verifies
every copied release file against ``checksums.json`` and writes ``bundle.json`` with the
Git commit and file hashes. Upload the resulting ZIP as a private Kaggle dataset yourself.

    uv run python tools/vit5_kaggle_bundle.py --split data/processed/<release> \
        --output tmp/kaggle/smartnotice-vit5
"""

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE_FILES = (
    "record.json",
    "assignments.jsonl",
    "checksums.json",
    "train/notices.jsonl",
    "train/annotations.jsonl",
    "validation/notices.jsonl",
    "validation/annotations.jsonl",
    "test/notices.jsonl",
    "domain_test/notices.jsonl",
)
CODE_FILES = ("pyproject.toml", "uv.lock", "README.md")
CODE_GLOBS = ("src/**/*.py", "tools/vit5_*.py")


def sha256(path: Path) -> str:
    """Return the SHA-256 of the file bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args: str) -> str:
    """Run a Git command in the repository and return its output."""
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def main() -> None:
    """Copy, verify, describe, and zip the bundle."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit(f"Refusing to overwrite {args.output}")
    manifest = json.loads((args.split / "checksums.json").read_text(encoding="utf-8"))
    files = {}
    data_root = args.output / "data" / args.split.name
    for name in RELEASE_FILES:
        source = args.split / name
        if name != "checksums.json" and manifest.get(name) != sha256(source):
            raise SystemExit(f"Release checksum mismatch: {name}")
        target = data_root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files[f"data/{args.split.name}/{name}"] = sha256(target)
    code = [ROOT / name for name in CODE_FILES]
    code += [path for pattern in CODE_GLOBS for path in sorted(ROOT.glob(pattern))]
    for source in code:
        relative = source.relative_to(ROOT).as_posix()
        if "__pycache__" in relative:
            continue
        target = args.output / "code" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files[f"code/{relative}"] = sha256(target)
    description = {
        "git_commit": git("rev-parse", "HEAD"),
        "uncommitted_code_changes": bool(git("status", "--porcelain", "--", "src", "tools")),
        "release": args.split.name,
        "excluded": "reference annotations of test and domain_test",
        "files": files,
    }
    (args.output / "bundle.json").write_text(
        json.dumps(description, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    archive = shutil.make_archive(str(args.output), "zip", args.output)
    print(json.dumps({"archive": archive, "files": len(files)} | description, indent=2)[:600])


if __name__ == "__main__":
    main()
