"""Tests for US-2: scripts/check_public.py (leak checker before publishing).

Run: .venv/bin/python -m unittest discover -s tests

No network. scan_repo and main run on throwaway git repositories. The real
patterns are not in the repository: these tests only use dummy patterns.
"""

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def load_script(name: str):
    """Load scripts/<name>.py from its path, as `python scripts/<name>.py` would."""
    path = SCRIPTS / f"{name}.py"
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(f"_us2_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Isolated git: no user/system config, fixed identity for fixture commits.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "fixture@example.com",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "fixture@example.com",
}


def git(cwd, *args, check=True) -> str:
    env = {**os.environ, **GIT_ENV}
    out = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    if check and out.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {out.stderr}")
    return out.stdout.strip()


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "master")
    return path


def commit_files(repo: Path, files: dict, message: str = "fixture") -> str:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
        git(repo, "add", "--", rel)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


PATTERNS_TEXT = "# dummy patterns\n\nacme-secret\n\\bfoo\\b\n  \n# bar\n"


class CheckPublicTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cp = load_script("check_public")

    def setUp(self):
        # No pattern from the real environment.
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("PUBLIC_CHECK_TERMS", None)
        self.patterns = self.cp.parse_patterns(PATTERNS_TEXT)


class NoListInRepoTest(CheckPublicTestCase):
    def test_script_has_no_builtin_list(self):
        self.assertFalse(hasattr(self.cp, "FORBIDDEN"))
        self.assertFalse(hasattr(self.cp, "ALLOWED_FILES"))


class ParsePatternsTest(CheckPublicTestCase):
    def test_comments_and_blank_lines_are_ignored(self):
        self.assertEqual([p.pattern for p in self.patterns], ["acme-secret", r"\bfoo\b"])

    def test_patterns_ignore_case(self):
        self.assertTrue(self.patterns[0].search("ACME-Secret"))


class LoadPatternsTest(CheckPublicTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_from_env(self):
        os.environ["PUBLIC_CHECK_TERMS"] = "acme-secret\nother"
        self.assertEqual([p.pattern for p in self.cp.load_patterns(self.root)], ["acme-secret", "other"])

    def test_from_file(self):
        (self.root / ".public-terms").write_text(PATTERNS_TEXT, encoding="utf-8")
        self.assertEqual([p.pattern for p in self.cp.load_patterns(self.root)], ["acme-secret", r"\bfoo\b"])

    def test_env_wins_over_file(self):
        (self.root / ".public-terms").write_text("from-file\n", encoding="utf-8")
        os.environ["PUBLIC_CHECK_TERMS"] = "from-env"
        self.assertEqual([p.pattern for p in self.cp.load_patterns(self.root)], ["from-env"])

    def test_empty_env_falls_back_to_file(self):
        (self.root / ".public-terms").write_text("from-file\n", encoding="utf-8")
        os.environ["PUBLIC_CHECK_TERMS"] = " \n# only a comment\n"
        self.assertEqual([p.pattern for p in self.cp.load_patterns(self.root)], ["from-file"])

    def test_nothing_configured(self):
        self.assertEqual(self.cp.load_patterns(self.root), [])


class ScanTextTest(CheckPublicTestCase):
    def test_pattern_is_found_with_line_number(self):
        hits = self.cp.scan_text("clean line\nsee acme-secret here\n", self.patterns)
        self.assertEqual(hits, [(2, "acme-secret")])

    def test_match_ignores_case(self):
        self.assertEqual(self.cp.scan_text("X ACME-SECRET X", self.patterns), [(1, "acme-secret")])

    def test_regex_word_boundary(self):
        self.assertEqual(self.cp.scan_text("a foo b", self.patterns), [(1, r"\bfoo\b")])
        self.assertEqual(self.cp.scan_text("food football", self.patterns), [])

    def test_clean_text_gives_nothing(self):
        self.assertEqual(self.cp.scan_text("hello\nuser@example.com\n", self.patterns), [])
        self.assertEqual(self.cp.scan_text("", self.patterns), [])

    def test_line_numbers_are_one_based_and_in_order(self):
        text = "\n".join(["a", "acme-secret", "b", "c", "x foo", "d"])
        self.assertEqual(
            self.cp.scan_text(text, self.patterns), [(2, "acme-secret"), (5, r"\bfoo\b")]
        )


class RepoFixture(CheckPublicTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = init_repo(Path(self._tmp.name) / "repo")


class ScanRepoTest(RepoFixture):
    def scan(self):
        return self.cp.scan_repo(self.repo, self.patterns)

    def test_tracked_leak_is_reported_with_relative_path(self):
        commit_files(self.repo, {"sub/dir/notes.txt": "ok\nok\ncontact acme-secret\n"})
        self.assertEqual(self.scan(), [("sub/dir/notes.txt", 3, "acme-secret")])

    def test_leak_in_path_is_reported_as_line_0(self):
        commit_files(self.repo, {"docs/acme-secret.txt": "clean\n"})
        self.assertEqual(self.scan(), [("docs/acme-secret.txt", 0, "acme-secret")])

    def test_untracked_file_is_ignored(self):
        commit_files(self.repo, {"clean.txt": "nothing here\n"})
        (self.repo / "untracked.txt").write_text("acme-secret", encoding="utf-8")
        self.assertEqual(self.scan(), [])

    def test_file_with_nul_byte_is_binary_and_ignored(self):
        commit_files(self.repo, {"logo.bin": b"\x89PNG\x00\x01acme-secret\xff"})
        self.assertEqual(self.scan(), [])

    def test_non_utf8_file_is_read_as_latin1(self):
        commit_files(self.repo, {"old.txt": "caf\xe9\nacme-secret\n".encode("latin-1")})
        self.assertEqual(self.scan(), [("old.txt", 2, "acme-secret")])

    def test_no_file_is_excluded(self):
        commit_files(
            self.repo,
            {
                "scripts/check_public.py": "X = 'acme-secret'\n",
                "tests/test_check_public.py": "X = 'acme-secret'\n",
            },
        )
        self.assertEqual(
            [(p, l) for p, l, _ in self.scan()],
            [("scripts/check_public.py", 1), ("tests/test_check_public.py", 1)],
        )

    def test_patterns_default_to_load_patterns(self):
        commit_files(self.repo, {"notes.txt": "acme-secret\n"})
        os.environ["PUBLIC_CHECK_TERMS"] = "acme-secret"
        self.assertEqual(self.cp.scan_repo(self.repo), [("notes.txt", 1, "acme-secret")])

    def test_clean_repo_gives_nothing(self):
        commit_files(self.repo, {"README.md": "# Demo\nuser@example.com\n"})
        self.assertEqual(self.scan(), [])


class MainTest(RepoFixture):
    def run_main(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.cp.main(argv)
        return code, out.getvalue()

    def test_leak_returns_1_and_prints_path_line_pattern(self):
        os.environ["PUBLIC_CHECK_TERMS"] = PATTERNS_TEXT
        commit_files(self.repo, {"notes.txt": "fine\nACME-secret\n"})
        code, out = self.run_main([str(self.repo)])
        self.assertEqual(code, 1)
        self.assertIn("notes.txt:2: acme-secret", out)

    def test_clean_repo_returns_0(self):
        os.environ["PUBLIC_CHECK_TERMS"] = PATTERNS_TEXT
        commit_files(self.repo, {"notes.txt": "fine\n"})
        code, out = self.run_main([str(self.repo)])
        self.assertEqual(code, 0)
        self.assertNotIn("notes.txt:", out)

    def test_reads_public_terms_file_at_root(self):
        (self.repo / ".public-terms").write_text("acme-secret\n", encoding="utf-8")
        commit_files(self.repo, {"notes.txt": "acme-secret\n"})
        code, _ = self.run_main([str(self.repo)])
        self.assertEqual(code, 1)

    def test_no_pattern_returns_2_with_a_message(self):
        commit_files(self.repo, {"notes.txt": "acme-secret\n"})
        code, out = self.run_main([str(self.repo)])
        self.assertEqual(code, 2)
        self.assertIn("PUBLIC_CHECK_TERMS", out)
        self.assertIn(".public-terms", out)


class OddTreeTest(RepoFixture):
    def test_submodule_is_skipped(self):
        head = commit_files(self.repo, {"notes.txt": "clean\n"})
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
        git(self.repo, "commit", "-q", "-m", "submodule")
        self.assertEqual(self.cp.scan_repo(self.repo, self.patterns), [])

    def test_non_utf8_file_name_is_scanned(self):
        name = os.fsdecode(b"caf\xe9-acme-secret.txt")
        commit_files(self.repo, {name: "clean\n"})
        hits = self.cp.scan_repo(self.repo, self.patterns)
        self.assertEqual([(l, p) for _, l, p in hits], [(0, "acme-secret")])

    def test_cli_prints_odd_names_without_traceback(self):
        name = os.fsdecode(b"caf\xe9-acme-secret.txt")
        commit_files(self.repo, {name: "clean\n"})
        head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
        git(self.repo, "commit", "-q", "-m", "submodule")
        out = subprocess.run(
            [sys.executable, str(SCRIPTS / "check_public.py"), str(self.repo)],
            capture_output=True, env={**os.environ, "PUBLIC_CHECK_TERMS": "acme-secret"},
        )
        self.assertEqual(out.returncode, 1)
        self.assertNotIn(b"Traceback", out.stderr)
        self.assertIn(b":0: acme-secret", out.stdout)


if __name__ == "__main__":
    unittest.main()
