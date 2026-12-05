#!/usr/bin/env python3
"""Move ALL the content of a folder to another one.

Usage:
    python scripts/move_folder.py <account> <source_folder> <dest_folder>

Example:
    python scripts/move_folder.py personal Old Trash
"""

import sys
from pathlib import Path

from imap_tools import AND

# Run from the repository root (python scripts/<name>.py): make the root
# modules importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import load_config  # noqa: E402
from imap_client import open_mailbox  # noqa: E402


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2

    account_name, source, dest = sys.argv[1], sys.argv[2], sys.argv[3]
    config = load_config()
    account = config.get_account(account_name)

    with open_mailbox(account, folder=source) as mb:
        uids = mb.uids(AND(all=True))
        total = len(uids)
        print(f"{total} message(s) in {source}")
        if total == 0:
            return 0
        print(f"Moving to {dest}...")
        mb.move(uids, dest)
        print(f"OK: {total} message(s) moved from {source} to {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
