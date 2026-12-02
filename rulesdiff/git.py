"""Read exact committed trees and blobs without checking them out."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess


MAX_FILE_BYTES = 8 * 1024 * 1024
OBJECT_ID = re.compile(rb"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
ENTRY_KINDS = {
    b"040000": "tree",
    b"100644": "file",
    b"100755": "file",
    b"120000": "symlink",
    b"160000": "gitlink",
}


class GitError(RuntimeError):
    pass


@dataclass(frozen=True)
class Entry:
    kind: str
    size: int


class Repository:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
                        GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="")
        self.root = Path(os.fsdecode(self.run("rev-parse", "--show-toplevel").removesuffix(b"\n"))).resolve()

    def command(self, *args):
        return ["git", "-C", str(self.directory), *args]

    def run(self, *args):
        result = subprocess.run(self.command(*args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, env=self.env, check=False)
        if result.returncode:
            raise GitError("Git could not " + {
                "rev-parse": "open the worktree or resolve the requested commit",
                "merge-base": "find a common ancestor. Fetch sufficient history first",
                "ls-tree": "read a committed tree",
                "cat-file": "read a committed blob. Fetch the missing objects first",
            }.get(args[0], "read the repository") + ".")
        return result.stdout

    def commit(self, ref):
        return self.object_id(self.run("rev-parse", "--verify", "--end-of-options", ref + "^{commit}"))

    def merge_base(self, left, right):
        bases = self.run("merge-base", "--all", left, right).splitlines()
        if len(bases) != 1:
            raise GitError("More than one merge base exists. Select a specific base commit.")
        return self.object_id(bases[0])

    @staticmethod
    def object_id(value):
        candidate = value.strip()
        if not OBJECT_ID.fullmatch(candidate):
            raise GitError("Git returned an invalid object ID.")
        return candidate.decode("ascii")


class Snapshot:
    def __init__(self, repo, commit):
        self.repo = repo
        self.tree = repo.object_id(repo.run("rev-parse", "--verify", commit + "^{tree}"))
        self.trees = {}
        self.sizes = {}

    def _directory(self, tree):
        if tree not in self.trees:
            entries = {}
            for record in self.repo.run("ls-tree", "--full-tree", "-z", tree).split(b"\x00"):
                if record:
                    info, name = record.split(b"\t", 1)
                    mode, _, oid = info.split(b" ")
                    entries[os.fsdecode(name)] = ENTRY_KINDS[mode], self.repo.object_id(oid)
            self.trees[tree] = entries
        return self.trees[tree]

    def _object(self, path):
        if path == ".":
            return "tree", self.tree
        kind, oid = "tree", self.tree
        for name in path.split("/"):
            if kind != "tree" or not name or name in (".", ".."):
                return None
            child = self._directory(oid).get(name)
            if child is None:
                return None
            kind, oid = child
        return kind, oid

    def entry(self, path):
        obj = self._object(path)
        if obj is None:
            return None
        kind, oid = obj
        if kind not in ("file", "symlink"):
            return Entry(kind, 0)
        if oid not in self.sizes:
            self.sizes[oid] = int(self.repo.run("cat-file", "-s", oid))
        return Entry(kind, self.sizes[oid])

    def read(self, path, limit=None):
        entry = self.entry(path)
        if entry is None or entry.kind != "file":
            raise ValueError("Expected a regular, committed file.")
        size = entry.size
        oid = self._object(path)[1]
        wanted = size if limit is None else min(size, limit)
        if not 0 <= wanted <= MAX_FILE_BYTES:
            raise ValueError("Instruction file exceeds the reader's 8 MiB per-file limit.")
        if wanted == size:
            data = self.repo.run("cat-file", "blob", oid)
        elif wanted == 0:
            return b""
        else:
            with subprocess.Popen(self.repo.command("cat-file", "blob", oid), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.repo.env) as process:
                try:
                    data = process.stdout.read(wanted)
                finally:
                    if process.poll() is None:
                        process.terminate()
        if len(data) != wanted:
            raise GitError("Git returned an incomplete blob.")
        return data
