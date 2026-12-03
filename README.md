# agent-rules-diff

See which project instructions Codex and Claude Code would load at the same repository folder before and after a Git change. A new instruction file can change which other files load. An existing file can also lose its place in Codex's shared byte budget.

```sh
agent-rules-diff --base origin/main --head HEAD --merge-base --cwd packages/api
```

For example, if the base has a root `AGENTS.md` and the head adds `packages/api/CLAUDE.md`, Claude Code's default mode can drop the shared instructions at that folder. Codex still reads the same `AGENTS.md`.

```text
Codex
  No instruction changes.

Claude Code
  LOST       AGENTS.md
  ADDED      packages/api/CLAUDE.md
```

The abbreviated example shows file selection. The CLI also prints the reason for each change. Add `--diff` to see the instruction lines that were removed, added, or truncated. [한국어 사용 안내](사용%20안내.txt)

## Install

On macOS or Linux, use Git 2.29 or newer and Python 3.9 or newer. Download the executable and checksum into an empty directory.

```sh
release=https://github.com/erossx/agent-rules-diff/releases/download/v0.1.2
curl -fLO "$release/agent-rules-diff"
curl -fLO "$release/SHA256SUMS"
shasum -a 256 -c SHA256SUMS  # On Linux, use sha256sum -c SHA256SUMS
mkdir -p "$HOME/.local/bin"
install -m 755 agent-rules-diff "$HOME/.local/bin/agent-rules-diff"
export PATH="$HOME/.local/bin:$PATH"
agent-rules-diff --version
```

To update, download the desired release, verify its checksum, and replace the executable. You can also run `./agent-rules-diff` from a source checkout. [Releases](https://github.com/erossx/agent-rules-diff/releases)

## Compare a pull request

- `--base` and `--head` accept local Git commit IDs, branches or tags. `--merge-base` compares the head against its common ancestor with the base branch, which is useful when that branch has advanced. Fetch enough history before running the command.
- `--cwd` is relative to the repository root. It defaults to the folder from which you launch the command, or to the location selected by `--repo DIR`.
- `--path-case auto` follows the worktree's Git `core.ignoreCase` setting. Use `--path-case sensitive` for exact path matching on a case-sensitive runner, or `--path-case insensitive` for ASCII case-insensitive matching. If both revisions load the same instructions with different casing in the Git path or a Claude Code import, the report shows `path-changed`. It also shows the stored Git path when it differs from the lookup spelling. Ambiguous case-insensitive matches return exit 2.
- `--engine codex` or `--engine claude` limits the report to one tool. Codex defaults to a 32,768-byte project budget. Use `--codex-bytes N` to match your configuration and repeat `--codex-fallback FILENAME` to supply additional names in order.
- `--claude-mode` accepts `claude-md-or-agents-md` (default), `claude-md-and-agents-md`, `claude-md`, or `managed-only`. Use the same settings as the target session.
- `--all` shows file selections on both sides. `--json` always includes both file lists, their order and hashes. Adding `--diff` explicitly includes instruction text in either output format.

```sh
agent-rules-diff --base origin/main --head HEAD --merge-base --cwd packages/api \
  --fail-on-loss --json
```

The command returns 0 for a complete comparison. With `--fail-on-loss`, it returns 1 when it finds a previously visible file that is now excluded or further truncated. Exit 2 means the comparison is incomplete or the command could not run. Inspect the JSON changes and unresolved files for details.

## Scope

The tool reads committed Git objects. It does not check out, fetch, or run repository code. No agent installation, login, network request, or API key is needed for ordinary comparisons.

- The comparison predicts **project instruction selection at session startup** for a trusted local Git project. Model adherence is outside this scope. The case-insensitive mode folds ASCII letters. Unicode normalization and native filesystem-specific case folding are outside the model.
- Codex covers root-to-folder precedence, fallback names and the shared byte budget. Claude Code covers project ancestor instruction files, the explicit instruction mode and simple supported Markdown imports.
- Home-directory and managed instructions, deployment policy, custom project roots, dynamic subdirectory loads and `.claude/rules/` are outside the model. Agent settings are supplied as CLI flags and held constant across both commits. Symlinks, imports that require local approval and unsupported Markdown constructs are marked unresolved when relevant. Review differences in agent versions and runtime settings separately. [Codex guide](https://learn.chatgpt.com/docs/agent-configuration/agents-md) · [Claude Code guide](https://code.claude.com/docs/en/memory)

## Verify with the real CLIs

The runtime probes compare this tool's output against the instructions that installed **Codex CLI 0.171.0-alpha.13.2** and **Claude Code 2.1.334** assemble for disposable Git fixtures. A local HTTP endpoint captures synthetic markers from each request and deliberately stops it before inference. The probes use isolated configurations and no service credentials.

```sh
python3 -m unittest discover -s tests -v
python3 scripts/verify_codex.py --codex /path/to/codex
python3 scripts/verify_claude.py --claude /path/to/claude
python3 scripts/build_zipapp.py dist
```

[MIT license](LICENSE)
