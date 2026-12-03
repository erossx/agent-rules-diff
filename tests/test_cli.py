"""Verify committed-tree comparisons through the normal CLI entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "agent-rules-diff"


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rulesdiff-test-")
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.root = home / "fixture"
        self.root.mkdir()
        self.cwd = self.root / "packages" / "api service"
        self.cwd.mkdir(parents=True)
        self.env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q", "--template=", "-b", "main")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        self.git("config", "core.hooksPath", os.devnull)
        (self.root / "AGENTS.md").write_text("Run the shared test suite.\n", encoding="utf-8")
        (self.cwd / "marker.txt").write_text("This directory exists in both commits.\n", encoding="utf-8")
        self.base = self.commit("Base")
        (self.cwd / "CLAUDE.md").write_text("Use the package conventions.\n", encoding="utf-8")
        self.head = self.commit("Pull request")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, text=True).strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def run_cli(self, *args, cwd=None, base=None, head=None):
        return subprocess.run([sys.executable, str(CLI), "--base", base or self.base,
                               "--head", head or self.head, *args], cwd=cwd or self.cwd,
                              env=self.env, capture_output=True, text=True, check=False)

    def test_real_commits_find_claude_loss_without_leaking_rule_text(self):
        (self.cwd / "CLAUDE.md").unlink()
        result = self.run_cli("--json", "--fail-on-loss")
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["cwd"], "packages/api service")
        self.assertEqual(report["engines"]["codex"]["changes"], [])
        changes = report["engines"]["claude"]["changes"]
        self.assertEqual([(row["path"], row["kind"]) for row in changes],
                         [("AGENTS.md", "lost"), ("packages/api service/CLAUDE.md", "added")])
        self.assertIn("Claude instruction", changes[0]["after"]["reason"])
        self.assertNotIn("shared test suite", result.stdout)

    def test_opt_in_diff_displays_missing_instruction_text(self):
        result = self.run_cli("--diff", "--engine", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-Run the shared test suite.", result.stdout)
        self.assertIn("+Use the package conventions.", result.stdout)

    def test_different_claude_mode_retains_agents(self):
        result = self.run_cli("--claude-mode", "claude-md-and-agents-md", "--json", "--fail-on-loss")
        self.assertEqual(result.returncode, 0, result.stderr)
        files = json.loads(result.stdout)["engines"]["claude"]["after"]["files"]
        self.assertEqual(files[0]["path"], "AGENTS.md")
        self.assertEqual(files[0]["status"], "loaded")

    def test_codex_budget_reports_the_lost_prefix_lines(self):
        (self.root / "AGENTS.md").write_text("base\n", encoding="utf-8")
        (self.cwd / "AGENTS.md").write_text("first\nsecond\n", encoding="utf-8")
        base = self.commit("Both instructions fit")
        (self.root / "AGENTS.md").write_text("base\nchange\n", encoding="utf-8")
        head = self.commit("Root instructions take more of the budget")
        result = self.run_cli("--engine", "codex", "--codex-bytes", "18", "--diff",
                              "--json", "--fail-on-loss", base=base, head=head)
        self.assertEqual(result.returncode, 1, result.stderr)
        rows = json.loads(result.stdout)["engines"]["codex"]["changes"]
        child = next(row for row in rows if row["path"].endswith("/AGENTS.md"))
        self.assertEqual(child["kind"], "truncated")
        self.assertEqual(child["after"]["bytes"], 6)
        self.assertIn("-second", child["diff"])

    def test_base_directory_missing_is_incomplete(self):
        result = self.run_cli("--json", "--engine", "codex", base=self.base + "^")
        self.assertEqual(result.returncode, 2)
        self.assertIn("resolve the requested commit", result.stderr)
        result = self.run_cli("--json", "--cwd", "missing", "--engine", "codex")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["engines"]["codex"]["before"]["directory"], "missing")

    def test_unresolved_symlink_cannot_prove_loss(self):
        (self.root / "AGENTS.override.md").symlink_to("/tmp/rulesdiff-unread-fixture.md")
        commit = self.commit("Unsupported symlink")
        result = self.run_cli("--json", "--engine", "codex", "--fail-on-loss", head=commit)
        self.assertEqual(result.returncode, 2, result.stderr)
        changes = json.loads(result.stdout)["engines"]["codex"]["changes"]
        self.assertTrue(changes)
        self.assertTrue(all(row["kind"] == "uncertain" for row in changes))

    def test_merge_base_excludes_non_pr_history(self):
        self.git("checkout", "-q", "-b", "pr")
        self.git("checkout", "-q", "--detach", self.base)
        (self.root / "AGENTS.md").write_text("Unrelated base branch change.\n", encoding="utf-8")
        target = self.commit("Target branch advanced")
        result = self.run_cli("--json", "--merge-base", base=target, head="pr")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["base_input_commit"], target)
        self.assertEqual(report["base_commit"], self.base)
        self.assertEqual(report["head_commit"], self.head)

    def case_renamed_head(self):
        # Stage both moves explicitly so Git records the new spelling even on
        # case-insensitive filesystems with core.ignoreCase enabled.
        self.git("mv", "AGENTS.md", "temporary-instructions.md")
        self.git("mv", "temporary-instructions.md", "agents.md")
        return self.commit("Rename instructions by case only")

    def assert_case_rename_result(self, result, retained):
        self.assertEqual(result.returncode, 0 if retained else 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["exit_code"], result.returncode)
        codex = report["engines"]["codex"]
        self.assertEqual(codex["before"]["files"][0]["path"], "AGENTS.md")
        self.assertEqual(len(codex["changes"]), 1)
        change = codex["changes"][0]
        self.assertEqual(change["kind"], "path-changed" if retained else "lost")
        if retained:
            self.assertEqual(change["before"]["path"], "AGENTS.md")
            self.assertEqual(change["after"]["source_path"], "agents.md")
            self.assertEqual(codex["after"]["files"][0]["status"], "loaded")
            self.assertEqual(codex["after"]["files"][0]["source_path"], "agents.md")

    def test_explicit_path_case_overrides_repository_setting(self):
        head = self.case_renamed_head()
        for mode, configured, retained in (("insensitive", "false", True),
                                           ("sensitive", "true", False)):
            with self.subTest(mode=mode, configured=configured):
                self.git("config", "core.ignoreCase", configured)
                result = self.run_cli("--json", "--engine", "codex", "--fail-on-loss",
                                      "--path-case", mode, head=head)
                self.assert_case_rename_result(result, retained)

    def test_auto_path_case_follows_repository_setting(self):
        head = self.case_renamed_head()
        for configured, retained in (("true", True), ("false", False)):
            self.git("config", "core.ignoreCase", configured)
            for options in ((), ("--path-case", "auto")):
                with self.subTest(configured=configured, options=options):
                    result = self.run_cli("--json", "--engine", "codex", "--fail-on-loss",
                                          *options, head=head)
                    self.assert_case_rename_result(result, retained)

    def test_insensitive_path_case_resolves_mixed_case_cwd(self):
        result = self.run_cli("--json", "--engine", "codex", "--fail-on-loss",
                              "--path-case", "insensitive", "--cwd", "PACKAGES/API SERVICE")
        self.assertEqual(result.returncode, 0, result.stderr)
        codex = json.loads(result.stdout)["engines"]["codex"]
        self.assertEqual(codex["changes"], [])
        self.assertEqual(codex["after"]["files"][0]["status"], "loaded")
        self.assertEqual(codex["after"]["files"][0]["path"], "AGENTS.md")

    def test_lowercase_claude_displaces_agents_in_insensitive_mode(self):
        self.git("mv", "packages/api service/CLAUDE.md", "packages/api service/temporary.md")
        self.git("mv", "packages/api service/temporary.md", "packages/api service/claude.md")
        head = self.commit("Track a lowercase Claude instruction")
        for case in ("insensitive", "sensitive"):
            with self.subTest(case=case):
                result = self.run_cli("--json", "--engine", "claude", "--path-case", case, head=head)
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)["engines"]["claude"]
                files = {row["path"]: row for row in report["after"]["files"]}
                if case == "insensitive":
                    self.assertEqual(files["AGENTS.md"]["status"], "skipped")
                    self.assertEqual(files["packages/api service/CLAUDE.md"]["source_path"],
                                     "packages/api service/claude.md")
                else:
                    self.assertEqual(files["AGENTS.md"]["status"], "loaded")
                    self.assertNotIn("packages/api service/CLAUDE.md", files)

    def test_claude_import_case_change_does_not_report_loss(self):
        instruction = self.cwd / "CLAUDE.md"
        (self.cwd / "extra.md").write_text("Keep this imported rule.\n", encoding="utf-8")
        instruction.write_text("@extra.md\n", encoding="utf-8")
        base = self.commit("Import the instruction")
        instruction.write_text("@ExTrA.md\n", encoding="utf-8")
        head = self.commit("Change only the import spelling")

        result = self.run_cli("--json", "--diff", "--engine", "claude", "--fail-on-loss",
                              "--path-case", "insensitive", base=base, head=head)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        changes = json.loads(result.stdout)["engines"]["claude"]["changes"]
        self.assertEqual([row["kind"] for row in changes], ["edited", "path-changed"])
        change = changes[1]
        self.assertEqual(change["before"]["path"], "packages/api service/extra.md")
        self.assertEqual(change["after"]["path"], "packages/api service/ExTrA.md")
        self.assertEqual(change["after"]["source_path"], "packages/api service/extra.md")
        self.assertEqual(change["before"]["sha256"], change["after"]["sha256"])
        self.assertNotIn("diff", change)

        (self.cwd / "extra.md").write_text("Run the updated imported rule.\n", encoding="utf-8")
        edited = self.commit("Edit the imported rule as well")
        result = self.run_cli("--json", "--diff", "--engine", "claude", "--fail-on-loss",
                              "--path-case", "insensitive", base=base, head=edited)
        self.assertEqual(result.returncode, 0, result.stderr)
        change = json.loads(result.stdout)["engines"]["claude"]["changes"][1]
        self.assertEqual(change["kind"], "edited")
        self.assertIn("-Keep this imported rule.", change["diff"])
        self.assertIn("+Run the updated imported rule.", change["diff"])

        result = self.run_cli("--json", "--engine", "claude", "--fail-on-loss",
                              "--path-case", "sensitive", base=base, head=head)
        self.assertEqual(result.returncode, 2, result.stderr)
        head_files = json.loads(result.stdout)["engines"]["claude"]["after"]["files"]
        self.assertTrue(any(row["path"].endswith("/ExTrA.md") and row["status"] == "unresolved"
                            for row in head_files))

    def test_claude_import_respects_case_mode_for_scope_and_repeated_references(self):
        nested = self.root / "nested"
        nested.mkdir()
        (self.root / "CLAUDE.md").write_text("@NeStEd/extra.md\n@nested/ExTrA.md\n", encoding="utf-8")
        (nested / "extra.md").write_text("Keep this imported rule.\n", encoding="utf-8")
        commit = self.commit("Import one file under two ASCII spellings")

        result = self.run_cli("--json", "--engine", "claude", "--path-case", "insensitive",
                              cwd=nested, base=commit, head=commit)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        files = json.loads(result.stdout)["engines"]["claude"]["after"]["files"]
        self.assertEqual([row["path"] for row in files if row["status"] == "loaded"],
                         ["CLAUDE.md", "NeStEd/extra.md"])
        self.assertEqual(next(row for row in files if row["path"] == "NeStEd/extra.md")["source_path"],
                         "nested/extra.md")

    def test_ambiguous_case_insensitive_path_is_incomplete(self):
        # Build the collision in the index: the working filesystem need not
        # support two files whose names differ only by case.
        blob = self.git("rev-parse", "HEAD:AGENTS.md")
        self.git("update-index", "--add", "--cacheinfo", "100644", blob, "agents.md")
        self.git("commit", "-qm", "Ambiguous instruction names")
        head = self.git("rev-parse", "HEAD")
        result = self.run_cli("--json", "--engine", "codex", "--fail-on-loss",
                              "--path-case", "insensitive", head=head)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Ambiguous case-insensitive Git path component",
                      result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
