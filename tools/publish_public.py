"""Build the public copy of the app on its own git branch, and push it only when asked.

The local history holds build notes and old paths, so the public copy is a separate branch (`public`) whose
snapshots hold only the files listed in PUBLIC. Each run makes one new snapshot on that branch from the
current local snapshot (HEAD), and refuses when a file holds a private word or is too big. Nothing in the
working folder changes.

    .venv\\Scripts\\python.exe tools\\publish_public.py            make / update the public snapshot, list it
    .venv\\Scripts\\python.exe tools\\publish_public.py --push     ... then send it to GitHub (origin, branch main)

Commit your work first: this reads HEAD, not the files on disk.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "public"
PUBLIC = ["ygocol", "web", "tests", "tools", "assets", "docs", "installer", "README.md", "HOW_TO_USE.md", "LICENSE",
          "requirements.txt", "run.py", "launch.pyw", ".gitignore"]
MAX_BYTES = 5 * 1024 * 1024
# words that must never be public: home paths, the local projects folder, the tailnet name, the account email
#   (the Windows user name is read at run time, so it is never written in this file)
_USER = re.escape(os.environ.get("USERNAME", "").encode()) or b"(?!x)x"
PRIVATE = re.compile(rb"(?i)(c:[\\/]+users[\\/]+(?!the-user|me\b|<|%|\{)[a-z0-9_.-]+|d:[\\/]+claudeprojects|"
                     rb"tail[0-9a-f]{6}\.ts\.net|@gmail\.com|" + _USER + rb")")


def git(*args, env=None, data=None) -> bytes:
    out = subprocess.run(["git", "-C", str(ROOT), *args], input=data, capture_output=True, env=env)
    if out.returncode:
        raise SystemExit("git %s failed: %s" % (args[0], out.stderr.decode("utf-8", "replace").strip()))
    return out.stdout


def build() -> tuple[str, list[tuple[str, int]]]:
    listing = git("ls-tree", "-r", "-l", "-z", "HEAD", "--", *PUBLIC).split(b"\0")
    entries, files, problems = [], [], []
    for line in filter(None, listing):
        meta, path = line.split(b"\t", 1)
        mode, kind, sha, size = meta.split()
        name = path.decode("utf-8")
        if kind != b"blob":
            continue
        size = int(size)
        if size > MAX_BYTES:
            problems.append("%s is %.1f MB (over 5 MB)" % (name, size / 1048576))
        body = git("cat-file", "blob", sha.decode())
        hit = PRIVATE.search(body)
        if hit:
            problems.append("%s holds a private word: %r" % (name, hit.group(0)[:40]))
        entries.append(b"%s %s %s\t%s" % (mode, kind, sha, path))
        files.append((name, size))
    if problems:
        raise SystemExit("Not published. Fix these first:\n  " + "\n  ".join(problems))
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("update-index", "--index-info", env=env, data=b"\n".join(entries) + b"\n")
        tree = git("write-tree", env=env).decode().strip()
    return tree, files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--push", action="store_true", help="send the public branch to GitHub (origin, as main)")
    args = ap.parse_args()
    tree, files = build()
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "-q", "--verify", "refs/heads/" + BRANCH],
                          capture_output=True).stdout.decode().strip()
    if head and git("rev-parse", head + "^{tree}").decode().strip() == tree:
        print("The public copy is already up to date (%s)." % head[:7])
    else:
        message = git("log", "-1", "--format=%B", "HEAD")
        if not head:
            message = b"First public version of the Yu-Gi-Oh! Collection app\n"
        parents = ["-p", head] if head else []
        commit = git("commit-tree", tree, *parents, data=message).decode().strip()
        git("update-ref", "refs/heads/" + BRANCH, commit)
        head = commit
        print("Public snapshot %s made from %s." % (commit[:7], git("rev-parse", "--short", "HEAD").decode().strip()))
    total = sum(size for _, size in files)
    tops = {}
    for name, size in files:
        top = name.split("/", 1)[0]
        tops[top] = tops.get(top, 0) + 1
    print("%d files, %.1f MB: %s" % (len(files), total / 1048576,
                                      ", ".join("%s %d" % kv for kv in sorted(tops.items()))))
    if args.push:
        out = subprocess.run(["git", "-C", str(ROOT), "push", "origin", BRANCH + ":main"], capture_output=True)
        print((out.stdout + out.stderr).decode("utf-8", "replace").strip())
        return out.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
