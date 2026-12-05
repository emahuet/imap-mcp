"""Tests for draft writing: long headers are not folded.

Run: .venv/bin/python -m unittest discover -s tests
"""

import sys
import unittest
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imap_client import draft_bytes  # noqa: E402

# Invented, long like an Outlook Message-ID (over 78 characters once in a header).
OUTLOOK_ID = (
    "<AB12CD34EF56GH78IJ90KL12MN34OP56QR78ST90UV12"
    "@AB12CD34EF56.EXAMPLE01.MAIL.EXAMPLE.COM>"
)


def draft(subject: str) -> EmailMessage:
    msg = EmailMessage()
    msg["To"] = "contact@example.com"
    msg["Subject"] = subject
    msg["In-Reply-To"] = OUTLOOK_ID
    msg["References"] = f"<start@example.com> {OUTLOOK_ID}"
    msg.set_content("Bonjour Alice,\n\nÀ lundi.\n")
    return msg


class DraftHeadersTest(unittest.TestCase):
    def test_long_message_id_stays_readable(self):
        raw = draft_bytes(draft("Re: Erratum - Devis rénovation cuisine"))
        self.assertIn(f"In-Reply-To: {OUTLOOK_ID}".encode(), raw)
        self.assertIn(OUTLOOK_ID.encode(), raw.split(b"References:")[1])
        self.assertNotIn(b"=3CAB12", raw)

    def test_long_accented_subject_keeps_its_spaces(self):
        subject = "Re: 3 invités sans réponse après la relance du comité de quartier"
        parsed = message_from_bytes(draft_bytes(draft(subject)))
        self.assertEqual(str(make_header(decode_header(parsed["Subject"]))), subject)

    def test_body_is_untouched(self):
        parsed = message_from_bytes(draft_bytes(draft("Objet")), policy=policy.default)
        self.assertEqual(parsed.get_content(), "Bonjour Alice,\n\nÀ lundi.\n")


if __name__ == "__main__":
    unittest.main()
