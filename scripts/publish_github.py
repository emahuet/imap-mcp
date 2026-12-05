#!/usr/bin/env python3
"""Publish the state of the forge to GitHub as one new commit.

The tree of --ref (<origin>/master by default, origin being fetched first) is
committed on top of the remote branch, without the forge history. Each
published commit ends with a "Published-From: <source sha>" trailer.

Nothing is pushed when:
  - a forbidden pattern (see check_public.py) is found in a path, a file,
    the commit message or the author identity;
  - GITHUB_AUTHOR_EMAIL is not a GitHub noreply address;
  - the remote branch has a tip without the trailer (a commit made outside
    this script, for example a README created on GitHub), unless --initial;
  - the tree did not change since the last publish.

--initial creates a root commit without parent and replaces the remote branch
(push with --force-with-lease on the tip that was read). On a missing branch
it is a normal first publish.

The current branch and the working tree are left untouched.

Usage:
    python scripts/publish_github.py -m "Commit message" [--remote github]
        [--branch main] [--origin origin] [--ref origin/master] [--initial]
        [--repo PATH]

The author and committer are "emahuet", with the address taken from
GITHUB_AUTHOR_EMAIL (default: emahuet@users.noreply.github.com).
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_public import (  # noqa: E402
    ENV_VAR,
    TERMS_FILE,
    display,
    load_patterns,
    scan_ref,
    scan_text,
)

AUTHOR_NAME = "emahuet"
DEFAULT_EMAIL = "emahuet@users.noreply.github.com"
NOREPLY_SUFFIX = "@users.noreply.github.com"
TRAILER = "Published-From"
TRAILER_RE = re.compile(rf"^{TRAILER}: [0-9a-f]{{40}}$", re.MULTILINE)
DEFAULT_REPO = Path(__file__).resolve().parent.parent


class PublishError(Exception):
    """A failure reported to the user as a plain message (exit code 1)."""


def git(repo: Path, *args: str, env: dict | None = None, check: bool = True):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=check, env=env,
        errors="replace",
    )


def clean_env(email: str) -> dict:
    """Environment for commit-tree: no inherited GIT_* variable (dates, paths...)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME=AUTHOR_NAME,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=AUTHOR_NAME,
        GIT_COMMITTER_EMAIL=email,
    )
    return env


def fetch_origin(repo: Path, origin: str) -> None:
    done = git(repo, "fetch", "--quiet", origin, check=False)
    if done.returncode != 0:
        raise PublishError(f"Cannot fetch {origin}: {done.stderr.strip()}")


def resolve(repo: Path, ref: str) -> tuple[str, str]:
    """(commit, tree) of a ref."""
    commit = git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    if commit.returncode != 0:
        raise PublishError(f"Unknown ref: {ref}")
    tree = git(repo, "rev-parse", f"{ref}^{{tree}}").stdout.strip()
    return commit.stdout.strip(), tree


def remote_tip(repo: Path, remote: str, branch: str) -> str | None:
    """Commit at the tip of the remote branch, or None if the branch does not exist.

    Raises PublishError when the remote cannot be reached (network, rights).
    """
    ref = f"refs/heads/{branch}"
    listed = git(repo, "ls-remote", "--exit-code", remote, ref, check=False)
    if listed.returncode == 2:
        return None  # the remote answered and has no such branch: first publish
    if listed.returncode != 0:
        raise PublishError(f"Cannot reach {remote}: {listed.stderr.strip()}")
    fetched = git(repo, "fetch", "--quiet", remote, ref, check=False)
    if fetched.returncode != 0:
        raise PublishError(f"Cannot fetch {remote}/{branch}: {fetched.stderr.strip()}")
    return git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()


def publish(args) -> int:
    repo = args.repo
    ref = args.ref or f"{args.origin}/master"

    email = os.environ.get("GITHUB_AUTHOR_EMAIL") or DEFAULT_EMAIL
    if not email.endswith(NOREPLY_SUFFIX):
        raise PublishError(
            f"GITHUB_AUTHOR_EMAIL must end with {NOREPLY_SUFFIX}: nothing published."
        )

    patterns = load_patterns(repo)
    if not patterns:
        print(f"No pattern configured: set {ENV_VAR} or create {TERMS_FILE}. Nothing published.")
        return 2

    if ref.startswith(f"{args.origin}/"):
        fetch_origin(repo, args.origin)
    source, tree = resolve(repo, ref)

    leaks = [("<commit message>", n, p) for n, p in scan_text(args.message, patterns)]
    leaks += [("<author>", n, p) for n, p in scan_text(f"{AUTHOR_NAME} <{email}>", patterns)]
    leaks += scan_ref(repo, ref, patterns)
    if leaks:
        for rel, line, pattern in leaks:
            print(f"{display(rel)}:{line}: {pattern}")
        print("Forbidden patterns found: nothing published.")
        return 1

    tip = remote_tip(repo, args.remote, args.branch)
    parent = None
    if tip and not args.initial:
        tip_message = git(repo, "log", "-1", "--format=%B", tip).stdout
        if not TRAILER_RE.search(tip_message):
            raise PublishError(
                f"{args.remote}/{args.branch} has a commit not made by this script "
                f"(no {TRAILER} trailer). Nothing published. Use --initial to replace "
                f"the branch with a fresh history."
            )
        if git(repo, "rev-parse", f"{tip}^{{tree}}").stdout.strip() == tree:
            print(f"Nothing to publish: {args.remote}/{args.branch} already has this tree.")
            return 0
        parent = tip

    cmd = ["-c", "commit.gpgSign=false", "commit-tree", tree,
           "-m", args.message, "-m", f"{TRAILER}: {source}"]
    if parent:
        cmd += ["-p", parent]
    sha = git(repo, *cmd, env=clean_env(email)).stdout.strip()

    push = ["push", "--quiet"]
    if args.initial and tip:
        push.append(f"--force-with-lease=refs/heads/{args.branch}:{tip}")
    pushed = git(repo, *push, args.remote, f"{sha}:refs/heads/{args.branch}", check=False)
    if pushed.returncode != 0:
        raise PublishError(f"Push to {args.remote} failed: {pushed.stderr.strip()}")
    print(f"Published {sha[:12]} to {args.remote}/{args.branch}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish a fresh-history commit to GitHub.")
    parser.add_argument("--remote", default="github")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--origin", default="origin", help="forge remote")
    parser.add_argument("--ref", default=None, help="default: <origin>/master")
    parser.add_argument("--initial", action="store_true",
                        help="replace the remote branch with a root commit")
    parser.add_argument("-m", "--message", required=True)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    args = parser.parse_args(argv)
    try:
        return publish(args)
    except PublishError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
