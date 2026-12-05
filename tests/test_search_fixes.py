"""Tests for search_emails fixes (accents, SPECIAL-USE folders).

Run: .venv/bin/python -m unittest discover -s tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imap_client import _build_query, pick_folder, search_charset  # noqa: E402

# A French Outlook account and a plain IMAP account (folder lists invented).
OUTLOOK_FR = [
    ("INBOX", ("\\HasNoChildren",)),
    ("Brouillons", ("\\Drafts",)),
    ("Éléments envoyés", ("\\Sent",)),
    ("Éléments supprimés", ("\\Marked", "\\Trash")),
]
PLAIN = [("INBOX", ()), ("Sent", ("\\UnMarked", "\\Sent"))]


class SearchCharsetTest(unittest.TestCase):
    def test_accent_switches_to_utf8(self):
        query = _build_query(None, None, None, None, "créances", None, None)
        self.assertEqual(search_charset(query), "UTF-8")

    def test_ascii_stays_ascii(self):
        query = _build_query(None, None, None, "facture", None, None, None)
        self.assertEqual(search_charset(query), "US-ASCII")


class PickFolderTest(unittest.TestCase):
    def test_exact_name_wins(self):
        self.assertEqual(pick_folder(PLAIN, "Sent"), "Sent")

    def test_sent_resolved_by_special_use(self):
        self.assertEqual(pick_folder(OUTLOOK_FR, "Sent"), "Éléments envoyés")

    def test_alias_is_case_insensitive(self):
        self.assertEqual(pick_folder(OUTLOOK_FR, "drafts"), "Brouillons")

    def test_unknown_folder_returns_none(self):
        self.assertIsNone(pick_folder(OUTLOOK_FR, "Factures"))


if __name__ == "__main__":
    unittest.main()
