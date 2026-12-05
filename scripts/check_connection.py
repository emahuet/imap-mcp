#!/usr/bin/env python3
"""Check the IMAP connection of each account configured in config.yaml.

Usage:
    python scripts/check_connection.py                # checks every account
    python scripts/check_connection.py personal work  # checks only these
"""

import sys
import time
from pathlib import Path

from imap_tools.errors import MailboxLoginError

# Run from the repository root (python scripts/<name>.py): make the root
# modules importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import AccountConfig, load_config  # noqa: E402
from imap_client import open_mailbox  # noqa: E402


def check_account(account: AccountConfig) -> bool:
    print(f"\n[{account.name}] {account.username} @ {account.host}:{account.port}")
    t0 = time.perf_counter()
    try:
        with open_mailbox(account) as mb:
            folders = list(mb.folder.list())
            unread = len(list(mb.uids("UNSEEN")))
            status = mb.folder.status("INBOX", ["MESSAGES"])
            total = status.get("MESSAGES", "?")
    except MailboxLoginError as e:
        print(f"  FAILED login: {e}")
        return False
    except Exception as e:
        print(f"  FAILED {type(e).__name__}: {e}")
        return False

    dt = (time.perf_counter() - t0) * 1000
    print(f"  OK in {dt:.0f} ms")
    print(f"  INBOX: {total} messages, {unread} unread")
    print(f"  Folders: {len(folders)}")
    for f in folders[:10]:
        print(f"    - {f.name}")
    if len(folders) > 10:
        print(f"    ... ({len(folders) - 10} more)")
    return True


def main() -> int:
    try:
        config = load_config()
    except Exception as e:
        print(f"Configuration error: {e}")
        return 2

    targets = sys.argv[1:] or config.account_names()

    unknown = [t for t in targets if t not in config.accounts]
    if unknown:
        print(f"Unknown accounts: {', '.join(unknown)}")
        print(f"Available: {', '.join(config.account_names())}")
        return 2

    results = {name: check_account(config.get_account(name)) for name in targets}

    print("\n--- Summary ---")
    for name, ok in results.items():
        print(f"  {name}: {'OK' if ok else 'FAILED'}")

    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
