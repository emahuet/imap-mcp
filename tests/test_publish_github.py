"""Tests for US-2: scripts/publish_github.py (fresh-history publish to GitHub).

Run: .venv/bin/python -m unittest discover -s tests

No network: the "origin" (forge) and "github" remotes are local bare
repositories. The script is loaded from its path and main() is called with
--repo pointing at a throwaway source repository. Patterns are dummy ones,
given through PUBLIC_CHECK_TERMS.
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


DEFAULT_EMAIL = "emahuet@users.noreply.github.com"
LEAK = "acme-secret"  # dummy forbidden pattern


class PublishTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pub = load_script("publish_github")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.src = init_repo(base / "src")
        self.remote = base / "github.git"
        self.origin = base / "origin.git"
        git(base, "init", "-q", "--bare", str(self.remote))
        git(base, "init", "-q", "--bare", "-b", "master", str(self.origin))
        git(self.src, "remote", "add", "github", str(self.remote))
        git(self.src, "remote", "add", "origin", str(self.origin))
        commit_files(self.src, {"README.md": "# Demo\n", "app.py": "print(1)\n"}, "first")
        commit_files(self.src, {"app.py": "print(2)\n"}, "second")
        self.push_origin()
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_AUTHOR_EMAIL"}
        env.update(GIT_ENV)
        env["PUBLIC_CHECK_TERMS"] = LEAK
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def push_origin(self):
        git(self.src, "push", "-q", "origin", "master")

    def origin_tree(self):
        return git(self.origin, "rev-parse", "master^{tree}")

    def publish(self, message="Initial public release", *extra):
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.pub.main(["--repo", str(self.src), "-m", message, *extra])
        return code, out.getvalue()

    def remote_sha(self, branch="main"):
        return git(self.remote, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False)

    def parents(self, sha):
        return git(self.remote, "rev-list", "--parents", "-n", "1", sha).split()[1:]

    def fmt(self, sha, spec):
        return git(self.remote, "log", "-1", f"--format={spec}", sha)

    # --- first publish ---------------------------------------------------

    def test_first_publish_is_a_root_commit_with_master_tree(self):
        code, _ = self.publish()
        self.assertEqual(code, 0)
        sha = self.remote_sha()
        self.assertTrue(sha, "main was not pushed")
        self.assertEqual(self.parents(sha), [])
        self.assertEqual(self.fmt(sha, "%T"), self.origin_tree())
        self.assertEqual(self.fmt(sha, "%s"), "Initial public release")

    def test_author_and_committer_default_to_noreply(self):
        self.publish()
        sha = self.remote_sha()
        self.assertEqual(self.fmt(sha, "%an|%ae"), f"emahuet|{DEFAULT_EMAIL}")
        self.assertEqual(self.fmt(sha, "%cn|%ce"), f"emahuet|{DEFAULT_EMAIL}")

    def test_author_email_comes_from_env(self):
        os.environ["GITHUB_AUTHOR_EMAIL"] = "12345+emahuet@users.noreply.github.com"
        self.publish()
        sha = self.remote_sha()
        self.assertEqual(self.fmt(sha, "%an|%ae"), "emahuet|12345+emahuet@users.noreply.github.com")
        self.assertEqual(self.fmt(sha, "%ce"), "12345+emahuet@users.noreply.github.com")

    def test_source_history_is_not_published(self):
        self.publish()
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "1")
        for sha in git(self.src, "rev-list", "master").split():
            out = subprocess.run(
                ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
                cwd=self.remote, capture_output=True, env={**os.environ, **GIT_ENV},
            )
            self.assertNotEqual(out.returncode, 0, f"source commit {sha} leaked to the remote")

    def test_branch_option(self):
        code, _ = self.publish("Release", "--branch", "public")
        self.assertEqual(code, 0)
        self.assertTrue(self.remote_sha("public"))
        self.assertFalse(self.remote_sha("main"))

    def test_ref_option(self):
        git(self.src, "checkout", "-q", "-b", "other")
        commit_files(self.src, {"extra.txt": "x\n"}, "other")
        git(self.src, "checkout", "-q", "master")
        self.publish("Release", "--ref", "other")
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), git(self.src, "rev-parse", "other^{tree}"))

    def test_message_is_required(self):
        with self.assertRaises(SystemExit) as ctx, redirect_stdout(io.StringIO()), mock.patch(
            "sys.stderr", io.StringIO()
        ):
            self.pub.main(["--repo", str(self.src)])
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertFalse(self.remote_sha())

    # --- later publishes -------------------------------------------------

    def test_second_publish_has_remote_tip_as_parent(self):
        self.publish()
        first = self.remote_sha()
        commit_files(self.src, {"app.py": "print(3)\n"}, "third")
        self.push_origin()
        code, _ = self.publish("Update")
        self.assertEqual(code, 0)
        second = self.remote_sha()
        self.assertNotEqual(second, first)
        self.assertEqual(self.parents(second), [first])
        self.assertEqual(self.fmt(second, "%T"), self.origin_tree())
        self.assertEqual(self.fmt(second, "%s"), "Update")
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "2")

    def test_same_tree_pushes_nothing(self):
        self.publish()
        first = self.remote_sha()
        code, out = self.publish("Nothing new")
        self.assertEqual(code, 0)
        self.assertIn("nothing to publish", out.lower())
        self.assertEqual(self.remote_sha(), first)

    # --- leak guard ------------------------------------------------------

    def test_leak_blocks_first_publish(self):
        commit_files(self.src, {"notes.txt": f"see {LEAK}\n"}, "leak")
        self.push_origin()
        code, _ = self.publish()
        self.assertEqual(code, 1)
        self.assertFalse(self.remote_sha())
        self.assertEqual(git(self.remote, "for-each-ref"), "")

    def test_leak_blocks_later_publish(self):
        self.publish()
        first = self.remote_sha()
        commit_files(self.src, {"notes.txt": f"see {LEAK}\n"}, "leak")
        self.push_origin()
        code, _ = self.publish("Update")
        self.assertEqual(code, 1)
        self.assertEqual(self.remote_sha(), first)

    def test_leak_in_path_blocks_publish(self):
        commit_files(self.src, {f"docs/{LEAK}.txt": "clean\n"}, "leak")
        self.push_origin()
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn(f"docs/{LEAK}.txt:0:", out)
        self.assertFalse(self.remote_sha())

    def test_leak_in_commit_message_blocks_publish(self):
        code, _ = self.publish(f"Release for {LEAK.upper()}")
        self.assertEqual(code, 1)
        self.assertFalse(self.remote_sha())

    def test_latin1_file_is_scanned(self):
        commit_files(self.src, {"old.txt": f"caf\xe9 {LEAK}\n".encode("latin-1")}, "latin1")
        self.push_origin()
        code, _ = self.publish()
        self.assertEqual(code, 1)
        self.assertFalse(self.remote_sha())

    def test_no_pattern_publishes_nothing(self):
        del os.environ["PUBLIC_CHECK_TERMS"]
        code, _ = self.publish()
        self.assertEqual(code, 2)
        self.assertFalse(self.remote_sha())

    # --- errors ------------------------------------------------------------

    def test_unknown_ref_is_a_clear_error(self):
        code, out = self.publish("Release", "--ref", "no-such-ref")
        self.assertEqual(code, 1)
        self.assertIn("no-such-ref", out)
        self.assertNotIn("Traceback", out)
        self.assertFalse(self.remote_sha())

    def test_unreachable_github_remote_is_an_error(self):
        git(self.src, "remote", "set-url", "github", str(Path(self._tmp.name) / "missing.git"))
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn("github", out)
        self.assertEqual(git(self.remote, "for-each-ref"), "")

    def test_unreachable_origin_is_an_error(self):
        git(self.src, "remote", "set-url", "origin", str(Path(self._tmp.name) / "missing.git"))
        code, _ = self.publish()
        self.assertEqual(code, 1)
        self.assertFalse(self.remote_sha())

    # --- source of the published tree ---------------------------------------

    def test_default_ref_is_origin_master_not_local_master(self):
        commit_files(self.src, {"local.txt": "not pushed\n"}, "local only")
        self.publish()
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), self.origin_tree())
        self.assertNotEqual(self.origin_tree(), git(self.src, "rev-parse", "master^{tree}"))

    def test_origin_is_fetched_first(self):
        # A commit pushed to the forge from elsewhere is published without a manual fetch.
        other = Path(self._tmp.name) / "other"
        git(Path(self._tmp.name), "clone", "-q", str(self.origin), str(other))
        commit_files(other, {"remote.txt": "from elsewhere\n"}, "elsewhere")
        git(other, "push", "-q", "origin", "master")
        self.publish()
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), self.origin_tree())


    # --- review 2: identity, trailer, --initial, ref, env, odd trees -------

    def push_foreign_commit(self):
        """A commit made on GitHub outside the script (e.g. a README from the UI)."""
        other = Path(self._tmp.name) / "gh-ui"
        init_repo(other)
        commit_files(other, {"README.md": "# Created on GitHub\n"}, "Initial commit")
        git(other, "push", "-q", str(self.remote), "master:refs/heads/main")
        return self.remote_sha()

    def test_non_noreply_email_is_refused(self):
        os.environ["GITHUB_AUTHOR_EMAIL"] = "someone@example.com"
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn("users.noreply.github.com", out)
        self.assertFalse(self.remote_sha())

    def test_author_identity_is_scanned(self):
        os.environ["PUBLIC_CHECK_TERMS"] = "acme-secret\nnoreply"
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn("<author>", out)
        self.assertFalse(self.remote_sha())

    def test_published_commit_has_source_trailer(self):
        self.publish()
        source = git(self.origin, "rev-parse", "master")
        self.assertIn(f"Published-From: {source}", self.fmt(self.remote_sha(), "%B"))

    def test_foreign_tip_is_refused(self):
        foreign = self.push_foreign_commit()
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn("--initial", out)
        self.assertEqual(self.remote_sha(), foreign)

    def test_initial_replaces_foreign_tip_with_root_commit(self):
        self.push_foreign_commit()
        code, _ = self.publish("Initial public release", "--initial")
        self.assertEqual(code, 0)
        sha = self.remote_sha()
        self.assertEqual(self.parents(sha), [])
        self.assertEqual(self.fmt(sha, "%T"), self.origin_tree())
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "1")

    def test_initial_on_missing_branch_is_a_first_publish(self):
        code, _ = self.publish("Initial public release", "--initial")
        self.assertEqual(code, 0)
        self.assertEqual(self.parents(self.remote_sha()), [])

    def test_initial_on_published_branch_restarts_history(self):
        self.publish()
        commit_files(self.src, {"app.py": "print(3)\n"}, "third")
        self.push_origin()
        code, _ = self.publish("Fresh start", "--initial")
        self.assertEqual(code, 0)
        self.assertEqual(self.parents(self.remote_sha()), [])

    def test_default_ref_follows_origin_option(self):
        git(self.src, "remote", "rename", "origin", "forge")
        code, _ = self.publish("Release", "--origin", "forge")
        self.assertEqual(code, 0)
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), self.origin_tree())

    def test_local_ref_does_not_fetch_origin(self):
        git(self.src, "remote", "set-url", "origin", str(Path(self._tmp.name) / "missing.git"))
        code, _ = self.publish("Release", "--ref", "master")
        self.assertEqual(code, 0)
        self.assertTrue(self.remote_sha())

    def test_inherited_git_dates_are_ignored(self):
        os.environ["GIT_AUTHOR_DATE"] = "2001-01-01T00:00:00+0000"
        os.environ["GIT_COMMITTER_DATE"] = "2001-01-01T00:00:00+0000"
        self.publish()
        sha = self.remote_sha()
        self.assertFalse(self.fmt(sha, "%as").startswith("2001"))
        self.assertFalse(self.fmt(sha, "%cs").startswith("2001"))

    def test_submodule_is_skipped(self):
        head = git(self.src, "rev-parse", "HEAD")
        git(self.src, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
        git(self.src, "commit", "-q", "-m", "submodule")
        self.push_origin()
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), self.origin_tree())

    def test_non_utf8_file_name_leak_is_reported(self):
        name = os.fsdecode(b"caf\xe9-" + LEAK.encode() + b".txt")
        commit_files(self.src, {name: "clean\n"}, "odd name")
        self.push_origin()
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn(":0: acme-secret", out)
        self.assertFalse(self.remote_sha())

    def test_non_utf8_clean_file_name_is_published(self):
        name = os.fsdecode(b"caf\xe9.txt")
        commit_files(self.src, {name: "clean\n"}, "odd name")
        self.push_origin()
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), self.origin_tree())

    # --- local state is untouched ---------------------------------------

    def test_current_branch_and_working_tree_do_not_move(self):
        git(self.src, "checkout", "-q", "-b", "feature")
        commit_files(self.src, {"feature.txt": "wip\n"}, "wip")
        (self.src / "app.py").write_text("print('dirty')\n", encoding="utf-8")
        (self.src / "scratch.txt").write_text("untracked\n", encoding="utf-8")
        before = (
            git(self.src, "symbolic-ref", "HEAD"),
            git(self.src, "rev-parse", "HEAD"),
            git(self.src, "rev-parse", "master"),
            git(self.src, "status", "--porcelain"),
            git(self.src, "diff"),
        )
        code, _ = self.publish()
        self.assertEqual(code, 0)
        after = (
            git(self.src, "symbolic-ref", "HEAD"),
            git(self.src, "rev-parse", "HEAD"),
            git(self.src, "rev-parse", "master"),
            git(self.src, "status", "--porcelain"),
            git(self.src, "diff"),
        )
        self.assertEqual(after, before)
        # The published tree is master's, not the feature branch nor the dirty files.
        self.assertEqual(self.fmt(self.remote_sha(), "%T"), self.origin_tree())


if __name__ == "__main__":
    unittest.main()
