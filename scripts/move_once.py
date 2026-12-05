#!/usr/bin/env python3
"""One-shot script to move UIDs to a folder.

Usage:
    python scripts/move_once.py <account> <dest_folder> <uid1> [<uid2> ...]

Example:
    python scripts/move_once.py personal Trash 1042 1057
"""

import sys
from pathlib import Path

# Run from the repository root (python scripts/<name>.py): make the root
# modules importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import load_config  # noqa: E402
from imap_client import move_emails  # noqa: E402


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2

    account_name = sys.argv[1]
    dest = sys.argv[2]
    uids = sys.argv[3:]

    config = load_config()
    account = config.get_account(account_name)

    result = move_emails(account, uids, dest, source_folder="INBOX")
    print(f"{result['moved']} message(s) moved from {result['source']} to {result['dest']}")
    for uid in result["uids"]:
        print(f"  - UID {uid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
