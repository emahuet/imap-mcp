#!/usr/bin/env python3
"""Check that no tracked file leaks private data before publishing.

The patterns are not stored in the repository. They are read from the
PUBLIC_CHECK_TERMS environment variable (one pattern per line) or, when it is
unset or empty, from the untracked file .public-terms at the repository root.
Each line is a Python regular expression, matched case-insensitively. Empty
lines and lines starting with # are ignored.

Every file tracked by git is scanned, path and content. Submodules are
skipped. Files with a NUL
byte are treated as binary and skipped. Other files are decoded as UTF-8, or
as latin-1 when that fails.

Prints one "path:line: pattern" line per hit (line 0 for a hit in the path).
Exit code: 0 if clean, 1 if something was found, 2 if no pattern is configured.

Usage:
    python scripts/check_public.py [repo_root]
"""

import os
import re
import subprocess
import sys
from pathlib import Path

ENV_VAR = "PUBLIC_CHECK_TERMS"
TERMS_FILE = ".public-terms"
DEFAULT_ROOT = Path(__file__).resolve().parent.parent

Hit = tuple[str, int, str]


def parse_patterns(text: str) -> list[re.Pattern]:
    """Compile one case-insensitive regex per line, skipping empty lines and comments."""
    patterns = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(re.compile(line, re.IGNORECASE))
    return patterns


def load_patterns(root: Path) -> list[re.Pattern]:
    """Patterns from PUBLIC_CHECK_TERMS, or else from <root>/.public-terms."""
    patterns = parse_patterns(os.environ.get(ENV_VAR, ""))
    if patterns:
        return patterns
    path = Path(root) / TERMS_FILE
    if path.is_file():
        return parse_patterns(path.read_text(encoding="utf-8"))
    return []


def scan_text(text: str, patterns: list[re.Pattern]) -> list[tuple[int, str]]:
    """Return (1-based line number, pattern) for each pattern found in a line."""
    hits: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        found = []
        for p in patterns:
            m = p.search(line)
            if m:
                found.append((m.start(), p.pattern))
        hits.extend((number, pattern) for _, pattern in sorted(found))
    return hits


def decode(data: bytes) -> str | None:
    """Text of a file, or None for a binary file (one with a NUL byte)."""
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=root, capture_output=True, check=True,
    ).stdout


def _names(out: bytes) -> list[str]:
    """Paths from a -z git listing. Names that are not UTF-8 keep their bytes
    as surrogates (surrogateescape), so they can still be opened."""
    return [n for n in out.decode("utf-8", "surrogateescape").split("\0") if n]


def display(rel: str) -> str:
    """A path safe to print, even when its name is not valid UTF-8."""
    return rel.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _scan_files(files, read, patterns) -> list[Hit]:
    hits: list[Hit] = []
    for rel in files:
        hits.extend((rel, 0, pattern) for _, pattern in scan_text(rel, patterns))
        text = read(rel)
        if text is not None:
            hits.extend((rel, line, pattern) for line, pattern in scan_text(text, patterns))
    return hits


def scan_repo(root: Path, patterns: list[re.Pattern] | None = None) -> list[Hit]:
    """Scan the working copy of the files tracked by git in `root`.

    Returns (relative path, line, pattern) for each hit, line 0 meaning the
    path itself. Untracked and binary files are skipped. Patterns default to
    load_patterns(root).
    """
    root = Path(root)
    if patterns is None:
        patterns = load_patterns(root)
    files = []
    for entry in _names(_git(root, "ls-files", "-s", "-z")):
        meta, _, path = entry.partition("\t")
        if not meta.startswith("160000"):  # submodules are skipped
            files.append(path)

    def read(rel: str) -> str | None:
        try:
            return decode((root / rel).read_bytes())
        except (FileNotFoundError, IsADirectoryError):
            return None

    return _scan_files(files, read, patterns)


def scan_ref(root: Path, ref: str, patterns: list[re.Pattern]) -> list[Hit]:
    """Same as scan_repo, on the files of a commit (`ref`) instead of the working copy."""
    root = Path(root)
    files = []
    for entry in _names(_git(root, "ls-tree", "-r", "-z", ref)):
        meta, _, path = entry.partition("\t")
        if meta.split()[1] == "blob":  # submodules (commit entries) are skipped
            files.append(path)

    def read(rel: str) -> str | None:
        return decode(_git(root, "show", f"{ref}:{rel}"))

    return _scan_files(files, read, patterns)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else DEFAULT_ROOT
    patterns = load_patterns(root)
    if not patterns:
        print(
            f"No pattern configured: set {ENV_VAR} or create {TERMS_FILE} "
            f"at the repository root (one regex per line)."
        )
        return 2
    hits = scan_repo(root, patterns)
    for rel, line, pattern in hits:
        print(f"{display(rel)}:{line}: {pattern}")
    if hits:
        print(f"{len(hits)} forbidden pattern(s) found.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
