"""Tests for US-2: the repository itself is ready to be published.

Run: .venv/bin/python -m unittest discover -s tests

Reads only tracked files (git ls-files) and example files; never .env nor
config.yaml. The leak patterns are not in the repository: the leak checks are
skipped when neither PUBLIC_CHECK_TERMS nor .public-terms is configured.
"""

import importlib.util
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return [line for line in out.stdout.splitlines() if line]


def read_text(rel: str) -> str | None:
    try:
        return (ROOT / rel).read_text(encoding="utf-8")
    except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
        return None


def load_check_public():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("_us2_repo_check_public", SCRIPTS / "check_public.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NoLeakTest(unittest.TestCase):
    def setUp(self):
        self.cp = load_check_public()
        if not self.cp.load_patterns(ROOT):
            self.skipTest("no leak pattern configured (PUBLIC_CHECK_TERMS or .public-terms)")

    def test_scan_repo_on_this_repo_is_empty(self):
        self.assertEqual(self.cp.scan_repo(ROOT), [])

    def test_check_public_runs_from_root_and_passes(self):
        out = subprocess.run(
            [sys.executable, "scripts/check_public.py"], cwd=ROOT, capture_output=True, text=True
        )
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


class NoRealFixtureTest(unittest.TestCase):
    def test_tests_hold_no_real_outlook_message_id(self):
        hits = [
            rel
            for rel in tracked_files()
            if rel.startswith("tests/")
            and "prod.outlook" + ".com" in (read_text(rel) or "").lower()
        ]
        self.assertEqual(hits, [])


class RepoLayoutTest(unittest.TestCase):
    def test_mcp_json_is_not_tracked(self):
        self.assertNotIn(".mcp.json", tracked_files())

    def gitignore_lines(self):
        return [l.strip() for l in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]

    def test_gitignore_ignores_claude_dir(self):
        lines = self.gitignore_lines()
        self.assertTrue(
            ".claude/" in lines or ".claude" in lines or "/.claude/" in lines, lines
        )

    def test_gitignore_ignores_mcp_json(self):
        lines = self.gitignore_lines()
        self.assertTrue(".mcp.json" in lines or "/.mcp.json" in lines, lines)

    def test_public_terms_is_ignored_and_not_tracked(self):
        lines = self.gitignore_lines()
        self.assertTrue(".public-terms" in lines or "/.public-terms" in lines, lines)
        self.assertNotIn(".public-terms", tracked_files())

    def test_license_is_mit(self):
        self.assertIn("LICENSE", tracked_files())
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", text)
        self.assertIn("Permission is hereby granted, free of charge", text)
        self.assertRegex(text, r"Copyright \(c\) \d{4} ")

    def test_old_root_scripts_are_gone(self):
        files = tracked_files()
        for name in ("move_once.py", "move_folder.py", "test_connection.py"):
            with self.subTest(name=name):
                self.assertNotIn(name, files)
                self.assertFalse((ROOT / name).exists())

    def test_scripts_live_in_scripts_dir(self):
        files = tracked_files()
        for name in ("move_once.py", "move_folder.py", "check_connection.py",
                     "check_public.py", "publish_github.py"):
            with self.subTest(name=name):
                self.assertIn(f"scripts/{name}", files)

    def test_move_scripts_import_from_root(self):
        # With no arguments they print usage and exit 2 before touching config or
        # the network; an import error would exit 1 with a traceback instead.
        for name in ("move_once.py", "move_folder.py"):
            with self.subTest(name=name):
                self.assertTrue((SCRIPTS / name).exists(), f"scripts/{name} is missing")
                out = subprocess.run(
                    [sys.executable, f"scripts/{name}"], cwd=ROOT, capture_output=True,
                    text=True, timeout=60,
                )
                self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
                self.assertNotIn("Traceback", out.stderr)

    def test_check_connection_compiles(self):
        # Not run: it would read config.yaml and open IMAP connections.
        source = (SCRIPTS / "check_connection.py").read_text(encoding="utf-8")
        compile(source, "check_connection.py", "exec")


class ExamplesTest(unittest.TestCase):
    def test_config_example_uses_only_example_com(self):
        text = (ROOT / "config.yaml.example").read_text(encoding="utf-8")
        emails = re.findall(r"[\w.+-]+@[\w.-]+", text)
        self.assertTrue(emails, "config.yaml.example has no address")
        self.assertEqual([e for e in emails if not e.lower().endswith("@example.com")], [])

    def test_config_example_accounts_are_personal_and_work(self):
        data = yaml.safe_load((ROOT / "config.yaml.example").read_text(encoding="utf-8"))
        self.assertEqual(sorted(data["accounts"]), ["personal", "work"])

    def test_env_example_matches_accounts(self):
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("IMAP_PERSONAL_PASSWORD", text)
        self.assertIn("IMAP_WORK_PASSWORD", text)


class WorkflowsTest(unittest.TestCase):
    def load(self, rel):
        path = ROOT / rel
        self.assertTrue(path.exists(), f"{rel} is missing")
        text = path.read_text(encoding="utf-8")
        yaml.safe_load(text)  # must be valid YAML
        return text

    def assert_runs_tests(self, text):
        self.assertIn("python -m unittest discover -s tests", text)
        self.assertIn("requirements.txt", text)

    def test_forgejo_workflow(self):
        text = self.load(".forgejo/workflows/tests.yml")
        self.assert_runs_tests(text)
        self.assertIn("scripts/check_public.py", text)
        self.assertIn("secrets.PUBLIC_CHECK_TERMS", text)
        self.assertIn("nikolaik/python-nodejs:python3.12-nodejs22-slim", text)
        self.assertIn("pull_request", text)

    def test_github_workflow(self):
        text = self.load(".github/workflows/tests.yml")
        self.assert_runs_tests(text)
        self.assertNotIn("check_public", text)
        self.assertIn("push", text)
        self.assertIn("pull_request", text)
        self.assertIn("3.10", text)
        self.assertIn("3.13", text)

    def test_workflows_are_tracked(self):
        files = tracked_files()
        self.assertIn(".forgejo/workflows/tests.yml", files)
        self.assertIn(".github/workflows/tests.yml", files)


class ReadmeTest(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_badge_points_to_github_workflow(self):
        self.assertIn("github.com/emahuet/imap-mcp/actions/workflows/tests.yml/badge.svg", self.text)

    def test_install_and_registration_are_documented(self):
        self.assertIn("3.10", self.text)
        self.assertIn("pip install -r requirements.txt", self.text)
        self.assertIn("config.yaml.example", self.text)
        self.assertIn("claude mcp add", self.text)


if __name__ == "__main__":
    unittest.main()
