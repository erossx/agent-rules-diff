import unittest
from types import SimpleNamespace

from rulesdiff.codex import resolve


class MemorySnapshot:
    def __init__(self, files=None, kinds=None):
        self.files = files or {}
        self.kinds = kinds or {}
        self.reads = []

    def entry(self, path):
        if path not in self.files and path not in self.kinds:
            return None
        return SimpleNamespace(kind=self.kinds.get(path, "file"), size=len(self.files.get(path, b"")))

    def read(self, path, limit=None):
        self.reads.append(path)
        if self.kinds.get(path, "file") != "file":
            raise AssertionError("Must never read symlinks or directories")
        return self.files[path][:limit]


class CodexTests(unittest.TestCase):
    def test_precedence_at_each_level_and_root_to_cwd_order(self):
        snapshot = MemorySnapshot({
            "AGENTS.override.md": b"override", "AGENTS.md": b"root ignored",
            "guide.md": b"fallback ignored", "sub/AGENTS.md": b"child",
            "sub/deep/guide.md": b"fallback", "other/AGENTS.md": b"not ancestor",
        })
        rules = resolve(snapshot, "sub/deep", fallback_names=["guide.md"])
        self.assertEqual([(r.path, r.content) for r in rules if r.status == "loaded"], [
            ("AGENTS.override.md", b"override"), ("sub/AGENTS.md", b"child"),
            ("sub/deep/guide.md", b"fallback"),
        ])
        self.assertEqual([r.path for r in rules if r.status == "skipped"], ["AGENTS.md", "guide.md"])
        self.assertNotIn("other/AGENTS.md", snapshot.reads)

    def test_empty_override_masks_default_without_using_budget(self):
        for content in (b"", b" \n\t", "\u2003\u3000".encode()):
            with self.subTest(content=content):
                snapshot = MemorySnapshot({"AGENTS.override.md": content, "AGENTS.md": b"ignore", "a/AGENTS.md": b"ok"})
                rules = resolve(snapshot, "a", budget=max(2, len(content)))
                self.assertEqual([r.status for r in rules], ["skipped", "skipped", "loaded"])

    def test_budget_is_shared_and_later_files_are_skipped(self):
        snapshot = MemorySnapshot({"AGENTS.md": b"123", "a/AGENTS.md": b"4567", "a/b/AGENTS.md": b"89"})
        rules = resolve(snapshot, "a/b", budget=5)
        self.assertEqual([(r.status, r.content) for r in rules], [("loaded", b"123"), ("partial", b"45"), ("skipped", b"")])
        self.assertNotIn("a/b/AGENTS.md", snapshot.reads)

    def test_utf8_byte_boundary_uses_replacement_not_character_truncation(self):
        rules = resolve(MemorySnapshot({"AGENTS.md": "가나다".encode()}), ".", budget=4)
        self.assertEqual(rules[0].status, "partial")
        self.assertEqual(rules[0].content, "가나다".encode()[:4])
        self.assertEqual(rules[0].content.decode("utf-8", errors="replace"), "가\ufffd")
        self.assertIn("U+FFFD", rules[0].reason)

    def test_invalid_utf8_is_loaded_and_raw_bytes_count_toward_budget(self):
        rules = resolve(MemorySnapshot({"AGENTS.md": b"\xff", "a/AGENTS.md": b"ok"}), "a", budget=3)
        self.assertEqual([(r.status, r.content) for r in rules], [("loaded", b"\xff"), ("loaded", b"ok")])

    def test_truncated_whitespace_prefix_does_not_consume_budget(self):
        rules = resolve(MemorySnapshot({"AGENTS.md": b"    hidden", "a/AGENTS.md": b"abc"}), "a", budget=3)
        self.assertEqual([r.status for r in rules], ["skipped", "loaded"])

    def test_rust_whitespace_differs_from_python(self):
        rules = resolve(MemorySnapshot({"AGENTS.md": b"\x1c"}), ".")
        self.assertEqual(rules[0].status, "loaded")

    def test_zero_budget_reads_nothing(self):
        snapshot = MemorySnapshot({"AGENTS.md": b"hello", "a/AGENTS.md": b"world"})
        self.assertEqual([r.status for r in resolve(snapshot, "a", budget=0)], ["skipped", "skipped"])
        self.assertEqual(snapshot.reads, [])

    def test_directory_candidate_allows_fallback(self):
        snapshot = MemorySnapshot({"AGENTS.md": b"ok"}, {"AGENTS.override.md": "tree"})
        self.assertEqual([r.status for r in resolve(snapshot, ".")], ["skipped", "loaded"])

    def test_fallback_order_duplicates_and_invalid_posix_names(self):
        snapshot = MemorySnapshot({"a.md": b"a", "b.md": b"b"})
        rules = resolve(snapshot, ".", fallback_names=["", ".", "..", "../x", "/x", "x\0x", "b.md", "b.md", "a.md"])
        self.assertEqual([(r.path, r.status) for r in rules], [("b.md", "loaded"), ("a.md", "skipped")])

    def test_symlink_does_not_follow_or_claim_known_budget(self):
        snapshot = MemorySnapshot({"AGENTS.md": b"maybe", "a/AGENTS.md": b"later"}, {"AGENTS.override.md": "symlink"})
        rules = resolve(snapshot, "a")
        self.assertEqual([r.status for r in rules], ["unresolved", "unresolved", "unresolved"])
        self.assertEqual(snapshot.reads, [])

    def test_shadowed_symlink_is_safely_skipped(self):
        snapshot = MemorySnapshot({"AGENTS.override.md": b"ok"}, {"AGENTS.md": "symlink"})
        self.assertEqual([r.status for r in resolve(snapshot, ".")], ["loaded", "skipped"])

    def test_zero_budget_skips_symlinks_and_possible_fallbacks(self):
        snapshot = MemorySnapshot({"AGENTS.md": b"maybe"}, {"AGENTS.override.md": "symlink"})
        self.assertEqual([r.status for r in resolve(snapshot, ".", budget=0)], ["skipped", "skipped"])
        self.assertEqual(snapshot.reads, [])

    def test_negative_budget_rejected(self):
        with self.assertRaises(ValueError):
            resolve(MemorySnapshot(), ".", budget=-1)


if __name__ == "__main__":
    unittest.main()
