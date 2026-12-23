"""
-----------------
- make_schema.py -
-----------------

Make the SQL schema of a SQLite database as a udl commit makes it, with no records in it: the
fixture tests/fixtures/databases/beb09701.sql (32.13), which a test opens with today's code to
show that an old database gets the columns, indexes and unique constraints a newer udl's kinds
have.

A fixture must stay old: run it only to add the schema of another old version (a commit before
a schema change), never to refresh an existing fixture:

    uv run python tests/fixtures/databases/make_schema.py <old-commit> \
        > tests/fixtures/databases/<old-commit>.sql
"""

# System Imports
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

OPEN = """
import asyncio
from udl.config import DBConnectionConfig
from udl.plugins.databases.sqlite import SQLitePlugin

async def main():
    config = DBConnectionConfig(name="local", plugin="sqlite", url="sqlite:///" + {path!r})
    async with SQLitePlugin(config):
        pass

asyncio.run(main())
"""


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: make_schema.py <git-commit>")
    commit = sys.argv[1]
    root = Path(__file__).resolve().parents[3]
    git = shutil.which("git")
    if git is None:
        sys.exit("git not found")
    with tempfile.TemporaryDirectory() as directory:
        worktree = Path(directory) / "udl"
        database = Path(directory) / "udl.db"
        subprocess.run(  # noqa: S603 - (the commit is the script's own argument)
            [git, "-C", str(root), "worktree", "add", "--detach", str(worktree), commit],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            environment = {**os.environ, "PYTHONPATH": str(worktree / "src")}
            subprocess.run(  # noqa: S603 - (the interpreter and code are our own)
                [sys.executable, "-c", OPEN.format(path=str(database))],
                check=True,
                env=environment,
            )
            with closing(sqlite3.connect(database)) as raw:
                sys.stdout.write("\n".join(raw.iterdump()) + "\n")
        finally:
            subprocess.run(  # noqa: S603 - (removing the worktree this script made)
                [git, "-C", str(root), "worktree", "remove", "--force", str(worktree)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


if __name__ == "__main__":
    main()
