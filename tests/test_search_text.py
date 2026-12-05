"""Tests for US-1: full-text search in search_emails (text / query).

Run: .venv/bin/python -m unittest discover -s tests

No network and no real IMAP server: the mailbox and the per-account search are
mocked. mcp_server loads config.yaml at import time, so config.load_config is
patched with a fake two-account config ("alpha", "beta") before importing it.
"""

import importlib
import re
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
import imap_client  # noqa: E402
from imap_client import _build_query, search_charset  # noqa: E402


def _fake_config() -> config.Config:
    """Two fake accounts, no secrets, nothing read from disk."""
    accounts = {
        name: config.AccountConfig(
            name=name,
            host=f"imap.{name}.invalid",
            port=993,
            username=f"user@{name}.invalid",
            password="not-a-real-password",
            ssl=True,
        )
        for name in ("alpha", "beta")
    }
    defaults = config.Defaults(folder="INBOX", fetch_limit=20, headers_only=True)
    return config.Config(accounts=accounts, defaults=defaults)


def _import_server():
    """Import mcp_server with load_config patched, so config.yaml is never read."""
    sys.modules.pop("mcp_server", None)
    with mock.patch("config.load_config", return_value=_fake_config()):
        return importlib.import_module("mcp_server")


SERVER = _import_server()


def _criteria(query) -> str:
    """IMAP search string produced by imap_tools for a query object."""
    return str(query)


class FakeMailbox:
    """Minimal stand-in for imap_tools.MailBox: records the fetch arguments."""

    def __init__(self):
        self.fetch_calls: list[tuple[tuple, dict]] = []
        self.folder = SimpleNamespace(
            list=lambda: [SimpleNamespace(name="INBOX", flags=())],
            set=lambda name: None,
        )

    def fetch(self, *args, **kwargs):
        self.fetch_calls.append((args, kwargs))
        return iter(())


def _run_client_search(**kwargs) -> FakeMailbox:
    """Call imap_client.search_emails against a fake mailbox; return the mailbox."""
    mb = FakeMailbox()

    @contextmanager
    def fake_open(_account):
        yield mb

    account = _fake_config().get_account("alpha")
    with mock.patch.object(imap_client, "open_mailbox", fake_open):
        imap_client.search_emails(
            account=account, folder="INBOX", limit=10, headers_only=True, **kwargs
        )
    return mb


def _fetch_query_and_charset(mb: FakeMailbox):
    args, kwargs = mb.fetch_calls[0]
    query = args[0] if args else kwargs.get("criteria")
    return _criteria(query), kwargs.get("charset")


# --- Criterion 1: text is sent to the server as an IMAP TEXT search ---------


class BuildQueryTextTest(unittest.TestCase):
    def test_text_becomes_imap_text_criterion(self):
        query = _build_query(None, None, None, None, None, None, None, text="invoice")
        self.assertIn('TEXT "invoice"', _criteria(query))

    def test_existing_positional_calls_unchanged(self):
        query = _build_query(None, None, None, "facture", None, None, None)
        self.assertNotIn("TEXT", _criteria(query))
        self.assertIn('SUBJECT "facture"', _criteria(query))

    def test_no_text_means_no_text_criterion(self):
        query = _build_query(None, None, None, None, None, None, None, text=None)
        self.assertNotIn("TEXT", _criteria(query))


class ClientSearchTextTest(unittest.TestCase):
    def test_client_fetch_receives_text_criterion(self):
        mb = _run_client_search(text="invoice")
        criteria, _ = _fetch_query_and_charset(mb)
        self.assertIn('TEXT "invoice"', criteria)


class ServerPassesTextTest(unittest.TestCase):
    def test_server_passes_text_to_client(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            SERVER.search_emails(account="alpha", text="invoice")
        m.assert_called_once()
        self.assertEqual(m.call_args.kwargs.get("text"), "invoice")

    def test_server_without_text_passes_none(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            SERVER.search_emails(account="alpha", subject="invoice")
        self.assertIsNone(m.call_args.kwargs.get("text"))


# --- Criterion 2: several words -> each word must be present (AND) ----------


class MultiWordTextTest(unittest.TestCase):
    def test_each_word_is_a_separate_text_criterion(self):
        query = _build_query(
            None, None, None, None, None, None, None, text="quarterly invoice"
        )
        criteria = _criteria(query)
        self.assertIn('TEXT "quarterly"', criteria)
        self.assertIn('TEXT "invoice"', criteria)
        self.assertNotIn('TEXT "quarterly invoice"', criteria)
        self.assertNotIn("OR", criteria)

    def test_extra_spaces_between_words_are_ignored(self):
        query = _build_query(
            None, None, None, None, None, None, None, text="  quarterly   invoice "
        )
        self.assertEqual(len(re.findall(r'TEXT "', _criteria(query))), 2)

    def test_client_fetch_receives_one_text_per_word(self):
        mb = _run_client_search(text="quarterly invoice")
        criteria, _ = _fetch_query_and_charset(mb)
        self.assertIn('TEXT "quarterly"', criteria)
        self.assertIn('TEXT "invoice"', criteria)


# --- Criteria 3, 4, 5: resolve_text (empty, alias, conflict) ----------------


class ResolveTextTest(unittest.TestCase):
    def test_both_none_returns_none(self):
        self.assertIsNone(imap_client.resolve_text(None, None))

    def test_text_alone_is_returned_stripped(self):
        self.assertEqual(imap_client.resolve_text("  invoice ", None), "invoice")

    # Criterion 3
    def test_empty_text_raises(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text("", None)

    def test_blank_text_raises(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text("   \t ", None)

    def test_blank_query_raises(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text(None, "  ")

    def test_empty_text_error_is_explicit(self):
        with self.assertRaises(ValueError) as ctx:
            imap_client.resolve_text("  ", None)
        self.assertRegex(str(ctx.exception).lower(), r"text|query")
        self.assertRegex(str(ctx.exception).lower(), r"empty|blank")

    # Criterion 4
    def test_query_alone_is_treated_as_text(self):
        self.assertEqual(imap_client.resolve_text(None, "invoice"), "invoice")

    def test_query_alone_is_stripped_like_text(self):
        self.assertEqual(
            imap_client.resolve_text(None, " invoice  "),
            imap_client.resolve_text(" invoice  ", None),
        )

    # Criterion 5
    def test_different_text_and_query_raise(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text("invoice", "receipt")

    def test_same_text_and_query_are_accepted(self):
        self.assertEqual(imap_client.resolve_text("invoice", " invoice "), "invoice")


class ServerTextValidationTest(unittest.TestCase):
    # Criterion 3, server side
    def test_blank_text_raises_without_calling_imap(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            with self.assertRaises(ValueError):
                SERVER.search_emails(account="alpha", text="   ")
        m.assert_not_called()

    def test_blank_text_raises_even_for_all_accounts(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            with self.assertRaises(ValueError):
                SERVER.search_emails(account="*", text="")
        m.assert_not_called()

    # Criterion 4, server side
    def test_query_alone_is_passed_as_text(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            SERVER.search_emails(account="alpha", query="invoice")
        self.assertEqual(m.call_args.kwargs.get("text"), "invoice")

    def test_query_and_text_give_the_same_call(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            SERVER.search_emails(account="alpha", query="invoice")
            SERVER.search_emails(account="alpha", text="invoice")
        first, second = m.call_args_list
        self.assertEqual(first.kwargs, second.kwargs)

    # Criterion 5, server side
    def test_conflicting_text_and_query_raise(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            with self.assertRaises(ValueError):
                SERVER.search_emails(account="alpha", text="invoice", query="receipt")
        m.assert_not_called()

    def test_conflicting_text_and_query_raise_for_all_accounts(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            with self.assertRaises(ValueError):
                SERVER.search_emails(account="*", text="invoice", query="receipt")
        m.assert_not_called()


# --- Criterion 6: text combined with other filters (AND) --------------------


class TextWithOtherFiltersTest(unittest.TestCase):
    def test_text_is_combined_with_other_criteria(self):
        query = _build_query(
            True, "alice@example.com", None, "report", None, None, None,
            flagged=True, text="invoice",
        )
        criteria = _criteria(query)
        self.assertIn('TEXT "invoice"', criteria)
        self.assertIn('SUBJECT "report"', criteria)
        self.assertIn('FROM "alice@example.com"', criteria)
        self.assertIn("UNSEEN", criteria)
        self.assertIn("FLAGGED", criteria)
        self.assertNotIn("OR", criteria)

    def test_server_passes_text_and_other_filters(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            SERVER.search_emails(
                account="alpha", text="invoice", subject="report", unseen=True,
                since="2026-01-01",
            )
        kwargs = m.call_args.kwargs
        self.assertEqual(kwargs.get("text"), "invoice")
        self.assertEqual(kwargs.get("subject"), "report")
        self.assertIs(kwargs.get("unseen"), True)
        self.assertIsNotNone(kwargs.get("since"))


# --- Criterion 7: accented text is sent as UTF-8 ----------------------------


class AccentedTextTest(unittest.TestCase):
    def test_accented_text_switches_to_utf8(self):
        query = _build_query(None, None, None, None, None, None, None, text="créances")
        self.assertIn("créances", _criteria(query))
        self.assertEqual(search_charset(query), "UTF-8")

    def test_client_fetch_uses_utf8_for_accented_text(self):
        mb = _run_client_search(text="créances")
        criteria, charset = _fetch_query_and_charset(mb)
        self.assertIn('TEXT "créances"', criteria)
        self.assertEqual(charset, "UTF-8")


# --- Criterion 8: account="*" with text, one failing account ----------------


class AllAccountsTextTest(unittest.TestCase):
    def test_failing_account_does_not_block_others(self):
        def fake_search(account, **kwargs):
            if account.name == "alpha":
                raise RuntimeError("connection refused")
            return [{"uid": "7", "subject": "Invoice"}]

        with mock.patch.object(
            SERVER.imap_client, "search_emails", side_effect=fake_search
        ) as m:
            results = SERVER.search_emails(account="*", text="invoice")

        self.assertEqual(m.call_count, 2)
        for call in m.call_args_list:
            self.assertEqual(call.kwargs.get("text"), "invoice")
        self.assertIn({"account": "alpha", "error": "connection refused"}, results)
        self.assertIn({"account": "beta", "uid": "7", "subject": "Invoice"}, results)


# --- Criteria 9 to 12: tool description -------------------------------------

FRENCH_WORDS = (
    "le", "la", "les", "des", "du", "une", "dans", "sur", "pour", "avec",
    "chaque", "compte", "comptes", "dossier", "défaut", "tous", "lus",
    "corps", "objet", "expéditeur", "destinataire", "recherche", "sinon",
    "renvoie", "entrée", "seulement",
)


class DescriptionTest(unittest.TestCase):
    def setUp(self):
        self.doc = SERVER.search_emails.__doc__ or ""
        self.lower = self.doc.lower()

    # Criterion 9
    def test_description_has_no_french_words(self):
        words = set(re.findall(r"[a-zàâçéèêëîïôûùüÿœ]+", self.lower))
        found = sorted(words & set(FRENCH_WORDS))
        self.assertEqual(found, [], f"French words in the description: {found}")

    def test_description_has_no_french_quotes(self):
        self.assertNotIn("«", self.doc)
        self.assertNotIn("»", self.doc)

    # Criterion 10
    def test_text_is_named_full_text_search(self):
        self.assertIn("full-text search", self.lower)

    def _arg_block(self, name: str) -> str:
        """Lines documenting one argument (its line plus continuation lines)."""
        match = re.search(
            rf"(?m)^(\s*){name}\b.*(?:\n\1\s+\S.*)*", self.doc
        )
        self.assertIsNotNone(match, f"{name} is not documented as an argument")
        return match.group(0).lower()

    def test_text_argument_is_documented(self):
        self.assertRegex(self.doc, r"(?m)^\s*text\b")

    def test_text_covers_subject_body_and_headers(self):
        block = self._arg_block("text")
        self.assertIn("subject", block)
        self.assertIn("body", block)
        self.assertRegex(block, r"\bheaders?\b")

    # Criterion 11
    def test_query_is_documented_as_alias_of_text(self):
        block = self._arg_block("query")
        self.assertRegex(block, r"alias|synonym")
        self.assertIn("text", block)

    # Criterion 12
    def test_description_warns_result_depends_on_server(self):
        self.assertRegex(self.lower, r"depends on the (imap )?server|server-dependent")

    def test_description_mentions_gmail_whole_words(self):
        self.assertIn("gmail", self.lower)
        self.assertRegex(self.lower, r"whole words?")


# --- Review fixes: quotes in text, blank text at the client level ----------


class TextQuotesTest(unittest.TestCase):
    def test_straight_quotes_are_stripped(self):
        criteria = _criteria(
            _build_query(None, None, None, None, None, None, None, text='"facture EDF"')
        )
        self.assertIn('TEXT "facture"', criteria)
        self.assertIn('TEXT "EDF"', criteria)
        self.assertNotIn('\\"', criteria)

    def test_typographic_quotes_are_stripped(self):
        criteria = _criteria(
            _build_query(
                None, None, None, None, None, None, None,
                text="\u201cfacture\u201d \u00ab EDF \u00bb",
            )
        )
        self.assertEqual(len(re.findall(r'TEXT "', criteria)), 2)
        self.assertIn('TEXT "facture"', criteria)
        self.assertIn('TEXT "EDF"', criteria)

    def test_quotes_only_text_raises(self):
        with self.assertRaises(ValueError):
            _build_query(None, None, None, None, None, None, None, text='" \u00ab \u00bb')

    def test_quotes_only_text_raises_in_resolve_text(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text('""', None)

    def test_server_refuses_quotes_only_text_for_all_accounts(self):
        with mock.patch.object(SERVER.imap_client, "search_emails", return_value=[]) as m:
            with self.assertRaises(ValueError):
                SERVER.search_emails(account="*", text="\u201c\u201d")
        m.assert_not_called()

    def test_description_mentions_quotes(self):
        self.assertIn("quotes", (SERVER.search_emails.__doc__ or "").lower())


class ClientBlankTextTest(unittest.TestCase):
    def _assert_refused_without_connection(self, text):
        opened = mock.MagicMock()
        account = _fake_config().get_account("alpha")
        with mock.patch.object(imap_client, "open_mailbox", opened):
            with self.assertRaises(ValueError):
                imap_client.search_emails(
                    account=account, folder="INBOX", limit=10, headers_only=True,
                    text=text,
                )
        opened.assert_not_called()

    def test_blank_text_is_refused_before_connecting(self):
        self._assert_refused_without_connection("   ")

    def test_empty_text_is_refused_before_connecting(self):
        self._assert_refused_without_connection("")

    def test_none_text_still_searches_without_text_criterion(self):
        mb = _run_client_search(text=None)
        criteria, _ = _fetch_query_and_charset(mb)
        self.assertNotIn("TEXT", criteria)


class ResolveTextNormalizationTest(unittest.TestCase):
    def test_extra_spaces_do_not_make_text_and_query_differ(self):
        self.assertEqual(
            imap_client.resolve_text("facture  EDF", "facture EDF"), "facture EDF"
        )

    def test_quotes_do_not_make_text_and_query_differ(self):
        self.assertEqual(imap_client.resolve_text('"facture"', "facture"), "facture")

    def test_same_value_whichever_alias_is_used(self):
        self.assertEqual(
            imap_client.resolve_text(' "facture"  EDF', None),
            imap_client.resolve_text(None, "facture EDF"),
        )

    def test_word_order_does_not_make_text_and_query_differ(self):
        # IMAP TEXT criteria are ANDed: word order does not change the search.
        self.assertEqual(
            imap_client.resolve_text("EDF facture", "facture EDF"), "EDF facture"
        )

    def test_different_words_still_raise(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text('"facture EDF"', "facture GDF")


class SingleQuotesTest(unittest.TestCase):
    def _criteria_for(self, text):
        return _criteria(
            _build_query(None, None, None, None, None, None, None, text=text)
        )

    def test_single_and_low_quotes_are_stripped(self):
        criteria = self._criteria_for(
            "'facture' \u2018EDF\u2019 \u201eloyer\u201c \u201ataxe\u2019 \u2039avis\u203a"
        )
        self.assertEqual(len(re.findall(r'TEXT "', criteria)), 5)
        for word in ("facture", "EDF", "loyer", "taxe", "avis"):
            self.assertIn(f'TEXT "{word}"', criteria)

    def test_apostrophe_inside_a_word_is_kept(self):
        criteria = self._criteria_for("l'EDF aujourd\u2019hui")
        self.assertIn('TEXT "l\'EDF"', criteria)
        self.assertIn('TEXT "aujourd\u2019hui"', criteria)

    def test_single_quotes_only_text_raises(self):
        with self.assertRaises(ValueError):
            imap_client.resolve_text("' \u2018\u2019 \u2039\u203a", None)


if __name__ == "__main__":
    unittest.main()
