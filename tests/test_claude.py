import unittest
from types import SimpleNamespace

from rulesdiff.claude import resolve


class Snapshot:
    def __init__(self, files=None, special=None):
        self.files = files or {}
        self.special = special or {}
        self.reads = []

    path_key = staticmethod(str)

    def entry(self, path):
        if path in self.special:
            return SimpleNamespace(kind=self.special[path], size=0)
        if path in self.files:
            return SimpleNamespace(kind="file", size=len(self.files[path]))
        return None

    def read(self, path, limit=None):
        self.reads.append(path)
        return self.files[path][:limit]


class ClaudeTests(unittest.TestCase):
    def test_fallback_loads_both_agents_locations_in_ancestor_order(self):
        snap = Snapshot({p: p.encode() for p in (
            "AGENTS.md", ".claude/AGENTS.md", "pkg/AGENTS.md", "pkg/deep/AGENTS.md",
        )})
        result = resolve(snap, "pkg")
        self.assertEqual([r.path for r in result], ["AGENTS.md", ".claude/AGENTS.md", "pkg/AGENTS.md"])
        self.assertTrue(all(r.status == "loaded" for r in result))

    def test_nested_claude_suppresses_all_ancestor_agents(self):
        snap = Snapshot({"AGENTS.md": b"root", "pkg/CLAUDE.local.md": b"local", "pkg/AGENTS.md": b"child"})
        result = {r.path: r for r in resolve(snap, "pkg")}
        self.assertEqual(result["AGENTS.md"].status, "skipped")
        self.assertEqual(result["pkg/AGENTS.md"].status, "skipped")
        self.assertEqual(result["pkg/CLAUDE.local.md"].status, "loaded")

    def test_both_mode_groups_each_directory_claude_then_agents(self):
        paths = ["CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/AGENTS.md", "pkg/CLAUDE.md", "pkg/AGENTS.md"]
        snap = Snapshot({p: p.encode() for p in paths})
        self.assertEqual([r.path for r in resolve(snap, "pkg", mode="claude-md-and-agents-md")], paths)

    def test_claude_and_managed_modes(self):
        snap = Snapshot({"CLAUDE.md": b"claude", "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".", mode="claude-md")], ["loaded", "skipped"])
        snap.reads.clear()
        self.assertTrue(all(r.status == "skipped" for r in resolve(snap, ".", mode="managed-only")))
        self.assertEqual(snap.reads, [])

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            resolve(Snapshot(), ".", mode="typo")

    def test_agents_identical_to_deeper_claude_is_deduplicated(self):
        snap = Snapshot({"AGENTS.md": b" same \n", "pkg/CLAUDE.md": b"same"})
        result = {r.path: r for r in resolve(snap, "pkg", mode="claude-md-and-agents-md")}
        self.assertEqual(result["AGENTS.md"].status, "skipped")

    def test_two_agents_with_equal_text_are_not_text_deduplicated(self):
        result = resolve(Snapshot({"AGENTS.md": b"same", "pkg/AGENTS.md": b"same"}), "pkg")
        self.assertEqual([r.status for r in result], ["loaded", "loaded"])

    def test_complex_imports_are_unresolved_and_never_read(self):
        snap = Snapshot({"CLAUDE.md": b"See @secret.md and @/etc/passwd", "secret.md": b"private"})
        result = resolve(snap, ".")
        self.assertEqual(result[0].status, "unresolved")
        self.assertIn("not expanded", result[0].reason)
        self.assertEqual(snap.reads, ["CLAUDE.md"])

    def test_code_and_email_do_not_warn_about_imports(self):
        text = b"Email test@example.com.\n`@one.md`\n```md\n@two.md\n```\n~~~\n@three.md\n~~~"
        self.assertEqual(resolve(Snapshot({"CLAUDE.md": text}), ".")[0].status, "loaded")

    def test_comments_are_explicitly_unresolved(self):
        self.assertEqual(resolve(Snapshot({"CLAUDE.md": b"<!-- note -->\nRules"}), ".")[0].status, "unresolved")
        self.assertEqual(resolve(Snapshot({"CLAUDE.md": b"```html\n<!-- note -->\n```"}), ".")[0].status, "loaded")

    def test_symlinks_are_not_followed_and_fallback_is_uncertain(self):
        snap = Snapshot({"AGENTS.md": b"agents"}, {"CLAUDE.md": "symlink"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["unresolved", "unresolved"])
        self.assertEqual(snap.reads, [])

    def test_known_claude_alongside_symlink_still_blocks_agents(self):
        snap = Snapshot({"CLAUDE.local.md": b"local", "AGENTS.md": b"agents"}, {"CLAUDE.md": "symlink"})
        self.assertEqual({r.path: r.status for r in resolve(snap, ".")}["AGENTS.md"], "skipped")

    def test_unsupported_locations_are_visible_but_not_read(self):
        snap = Snapshot({"AGENTS.override.md": b"override"}, {".claude/rules": "tree", ".agents": "tree"})
        result = resolve(snap, ".")
        self.assertEqual(len(result), 3)
        self.assertTrue(all(r.status == "skipped" for r in result))
        self.assertEqual(snap.reads, [])

    def test_invalid_utf8_and_oversized_files_warn_without_fallback(self):
        snap = Snapshot({"CLAUDE.md": b"\xff", "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["unresolved", "skipped"])
        class Huge(Snapshot):
            def entry(self, path):
                return SimpleNamespace(kind="file", size=8 * 1024 * 1024 + 1) if path == "CLAUDE.md" else None
        huge = Huge()
        self.assertEqual(resolve(huge, ".")[0].status, "skipped")
        self.assertEqual(huge.reads, [])

    def test_four_mib_is_included_but_one_byte_larger_is_skipped(self):
        snap = Snapshot({"CLAUDE.md": b"a" * (4 * 1024 * 1024)})
        self.assertEqual(resolve(snap, ".")[0].status, "loaded")
        snap.files["CLAUDE.md"] += b"a"
        snap.reads.clear()
        self.assertEqual(resolve(snap, ".")[0].status, "skipped")
        self.assertEqual(snap.reads, [])

    def test_oversized_claude_allows_fallback(self):
        snap = Snapshot({"CLAUDE.md": b"a" * (4 * 1024 * 1024 + 1), "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["skipped", "loaded"])

    def test_empty_claude_allows_fallback(self):
        snap = Snapshot({"CLAUDE.md": b"", "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["skipped", "loaded"])

    def test_blank_and_comment_only_claude_allow_fallback(self):
        for content in (b" \n\t", b"<!-- comment -->\n", b"<!-- first -->\n<!-- second -->\n"):
            snap = Snapshot({"CLAUDE.md": content, "AGENTS.md": b"agents"})
            self.assertEqual([r.status for r in resolve(snap, ".")], ["skipped", "loaded"])
            self.assertEqual(snap.reads.count("CLAUDE.md"), 1)

    def test_comments_around_prose_do_not_make_file_empty(self):
        snap = Snapshot({"CLAUDE.md": b"<!-- before -->\nReal rules\n<!-- after -->\n", "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["unresolved", "skipped"])

    def test_multiline_code_span_does_not_expand_import(self):
        snap = Snapshot({"CLAUDE.md": b"``a\n@AGENTS.md\nb``", "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["loaded", "skipped"])

    def test_fence_with_trailing_text_is_not_a_closing_fence(self):
        snap = Snapshot({"CLAUDE.md": b"```md\n```not-closed\n@AGENTS.md\n```", "AGENTS.md": b"agents"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["loaded", "skipped"])

    def test_common_agents_import_loads_once_in_claude_and_both_modes(self):
        for mode in ("claude-md", "claude-md-and-agents-md", "claude-md-or-agents-md"):
            snap = Snapshot({"CLAUDE.md": b"@AGENTS.md", "AGENTS.md": b"agents"})
            result = resolve(snap, ".", mode=mode)
            self.assertEqual([r.path for r in result], ["CLAUDE.md", "AGENTS.md"])
            self.assertEqual([r.status for r in result], ["loaded", "loaded"])
            self.assertEqual(snap.reads.count("AGENTS.md"), 1)
            self.assertIn("Imported by CLAUDE.md", result[1].reason)

    def test_relative_import_order_and_cycle_termination(self):
        snap = Snapshot({"CLAUDE.md": b"@./docs/guide.md", "docs/guide.md": b"@../CLAUDE.md", "pkg/CLAUDE.md": b"child"})
        result = resolve(snap, ".")
        self.assertEqual([r.path for r in result], ["CLAUDE.md", "docs/guide.md"])
        self.assertEqual(len(snap.reads), 2)

    def test_external_imports_never_read_and_warn(self):
        for content in (b"@../outside.md", b"@/tmp/outside.md", b"@~/outside.md"):
            snap = Snapshot({"CLAUDE.md": content})
            self.assertEqual(resolve(snap, ".")[0].status, "unresolved")
            self.assertEqual(snap.reads, ["CLAUDE.md"])

    def test_import_outside_cwd_is_approval_dependent_even_inside_repo(self):
        snap = Snapshot({"CLAUDE.md": b"@./guide.md", "guide.md": b"guide"})
        self.assertEqual(resolve(snap, "pkg")[0].status, "unresolved")
        self.assertEqual(snap.reads, ["CLAUDE.md"])

    def test_missing_import_warns_and_keeps_provenance(self):
        result = resolve(Snapshot({"CLAUDE.md": b"@missing.md"}), ".")
        self.assertEqual([r.status for r in result], ["unresolved", "unresolved"])
        self.assertEqual(result[1].path, "missing.md")

    def test_four_import_hops_limit(self):
        files = {"CLAUDE.md": b"@0.md"}
        files.update({f"{i}.md": f"@{i + 1}.md".encode() for i in range(6)})
        snap = Snapshot(files)
        result = resolve(snap, ".")
        self.assertEqual([r.path for r in result], ["CLAUDE.md", "0.md", "1.md", "2.md", "3.md"])
        self.assertEqual(len(snap.reads), 5)

    def test_symlinked_claude_directory_makes_fallback_uncertain(self):
        snap = Snapshot({"AGENTS.md": b"agents"}, {".claude": "symlink"})
        self.assertEqual([r.status for r in resolve(snap, ".")], ["unresolved", "unresolved"])
        self.assertEqual(snap.reads, [])


if __name__ == "__main__":
    unittest.main()
