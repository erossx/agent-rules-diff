"""Show how a Git change affects repository instructions at the same folder."""
import argparse
from dataclasses import replace
from difflib import unified_diff
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import unicodedata

from . import __version__, claude, codex
from .git import GitError, MAX_FILE_BYTES, Repository, Snapshot


ENGINES = ("codex", "claude")
ACTIVE = {"loaded", "partial"}


def printable(value):
    return "".join(char if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                   else ascii(char)[1:-1] for char in value)


def repo_path(value):
    if not value or value.startswith("/") or "\\" in value or ".." in value.split("/"):
        raise argparse.ArgumentTypeError("use a directory relative to the Git root")
    return "/".join(part for part in value.split("/") if part not in {"", "."}) or "."


def filename(value):
    if (not value or value in {".", ".."} or "/" in value or "\\" in value
            or any(unicodedata.category(char).startswith("C") for char in value)):
        raise argparse.ArgumentTypeError("use a filename without a directory or control characters")
    return value


def byte_budget(value):
    try:
        amount = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("use a whole number of bytes") from None
    if not 0 <= amount <= MAX_FILE_BYTES:
        raise argparse.ArgumentTypeError("use a byte budget between 0 and 8388608")
    return amount


def resolve(snapshot, cwd, engine, args):
    entry = snapshot.entry(cwd)
    if entry is None or entry.kind != "tree":
        return None
    if engine == "codex":
        rules = codex.resolve(snapshot, cwd, budget=args.codex_bytes, fallback_names=args.codex_fallback)
    else:
        rules = claude.resolve(snapshot, cwd, mode=args.claude_mode)
    if not snapshot.ignore_case:
        return rules
    return [replace(rule, source_path=snapshot.source_path(rule.path)) for rule in rules]


def describe(rules):
    if rules is None:
        return {"directory": "missing", "files": []}
    file_rows = []
    position = 0
    for rule in rules:
        index = None
        if rule.status in ACTIVE:
            position += 1
            index = position
        file_rows.append({"path": rule.path, "status": rule.status, "reason": rule.reason, "order": index,
                          "bytes": len(rule.content), "sha256": sha256(rule.content).hexdigest()
                          if rule.status in ACTIVE else None})
        if rule.source_path is not None and rule.source_path != rule.path:
            file_rows[-1]["source_path"] = rule.source_path
    return {"directory": "present", "files": file_rows}


def change_kind(before, after):
    old = before["status"] if before else "absent"
    new = after["status"] if after else "absent"
    if "unresolved" in (old, new):
        return "uncertain" if before != after else None
    if old in ACTIVE and new not in ACTIVE:
        return "lost"
    if old not in ACTIVE and new in ACTIVE:
        return "added"
    if old in ACTIVE and new in ACTIVE:
        if new == "partial" and (old != "partial" or after["bytes"] < before["bytes"]):
            return "truncated"
        if old == "partial" and new == "loaded":
            return "restored"
        if before["sha256"] != after["sha256"]:
            return "edited"
        if before["order"] != after["order"]:
            return "reordered"
        if (before["path"], before.get("source_path")) != (after["path"], after.get("source_path")):
            return "path-changed"
    if before != after:
        return "selection"
    return None


def compare(before, after, with_diff, *, path_key):
    base = describe(before)
    head = describe(after)
    rows = []
    if before is not None and after is not None:
        base_files = {path_key(row["path"]): row for row in base["files"]}
        head_files = {path_key(row["path"]): row for row in head["files"]}
        base_content = {rule.path: rule.content for rule in before if rule.status in ACTIVE}
        head_content = {rule.path: rule.content for rule in after if rule.status in ACTIVE}
        for key in dict.fromkeys([*base_files, *head_files]):
            old = base_files.get(key)
            new = head_files.get(key)
            kind = change_kind(old, new)
            if kind is None:
                continue
            change = {"path": (new or old)["path"], "kind": kind, "before": old, "after": new}
            if with_diff and kind in {"lost", "added", "truncated", "restored", "edited"}:
                old_bytes = base_content.get(old["path"], b"") if old else b""
                new_bytes = head_content.get(new["path"], b"") if new else b""
                old_lines = old_bytes.decode("utf-8", errors="replace").split("\n")
                new_lines = new_bytes.decode("utf-8", errors="replace").split("\n")
                change["diff"] = list(unified_diff(old_lines, new_lines, lineterm="", n=2))
            rows.append(change)
    incomplete = before is None or after is None or any(
        row["status"] == "unresolved" for side in (base, head) for row in side["files"])
    return {"before": base, "after": head, "changes": rows, "incomplete": incomplete}


def explanation(row):
    if row is None:
        return "absent"
    order = "" if row["order"] is None else f" #{row['order']}"
    source = f" [Git path {row['source_path']}]" if "source_path" in row else ""
    return f"{row['status']}{order} ({row['reason']}){source}"


def render(report, show_all):
    lines = [f"Folder: {printable(report['cwd'])}",
             f"Base: {report['base_commit'][:12]}    Head: {report['head_commit'][:12]}"]
    labels = {"codex": "Codex", "claude": "Claude Code"}
    for engine, result in report["engines"].items():
        lines.extend(("", labels[engine]))
        if any(result[side]["directory"] == "missing" for side in ("before", "after")):
            missing = [side for side in ("before", "after") if result[side]["directory"] == "missing"]
            lines.append("  Folder is absent or not a directory in: " + ", ".join(missing))
        elif not result["changes"]:
            lines.append("  No instruction changes.")
        for change in result["changes"]:
            lines.append(f"  {change['kind'].upper():10} {printable(change['path'])}")
            lines.append("    " + printable(explanation(change["before"])) + " -> "
                         + printable(explanation(change["after"])))
            lines.extend("    " + printable(line) for line in change.get("diff", ()))
        if result["incomplete"]:
            lines.append("  Comparison incomplete.")
        if show_all or result["incomplete"]:
            for side in ("before", "after"):
                for row in result[side]["files"]:
                    if show_all or row["status"] == "unresolved":
                        lines.append(f"    {side}: {printable(row['path'])}  {printable(explanation(row))}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agent-rules-diff", description=__doc__)
    parser.add_argument("--base", required=True, metavar="REF", help="base commit, branch or tag")
    parser.add_argument("--head", default="HEAD", metavar="REF", help="head commit, branch or tag (default HEAD)")
    parser.add_argument("--merge-base", action="store_true", help="start from the common ancestor for a PR diff")
    parser.add_argument("--repo", default=".", metavar="DIR", help="path to a Git worktree (default current directory)")
    parser.add_argument("--cwd", type=repo_path, metavar="DIR", help="folder relative to the Git root, defaults to the invocation folder")
    parser.add_argument("--engine", choices=("both", *ENGINES), default="both", help="resolve both engines or just one")
    parser.add_argument("--path-case", choices=("auto", "sensitive", "insensitive"), default="auto",
                        help="use Git core.ignoreCase, exact paths, or ASCII case-insensitive paths")
    parser.add_argument("--codex-bytes", type=byte_budget, default=32768, metavar="N",
                        help="Codex project instruction budget (default 32768)")
    parser.add_argument("--codex-fallback", type=filename, action="append", default=[], metavar="FILENAME",
                        help="additional Codex fallback filename (repeat in priority order)")
    parser.add_argument("--claude-mode", choices=claude.MODES, default=claude.MODES[0],
                        help="Claude Code Project instructions setting")
    parser.add_argument("--all", action="store_true", help="show all files and their selection state")
    parser.add_argument("--diff", action="store_true", help="include instruction text changes in the report")
    parser.add_argument("--json", action="store_true", help="write JSON including both complete file lists")
    parser.add_argument("--fail-on-loss", action="store_true", help="return 1 when a loaded file is lost or newly truncated")
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    args = parser.parse_args(argv)
    try:
        repo = Repository(args.repo)
        cwd = args.cwd or os.fsdecode(repo.directory.relative_to(repo.root)).replace(os.sep, "/")
        base = repo.commit(args.base)
        head = repo.commit(args.head)
        start = repo.merge_base(base, head) if args.merge_base else base
        ignore_case = repo.ignores_path_case() if args.path_case == "auto" else args.path_case == "insensitive"
        before = Snapshot(repo, start, ignore_case=ignore_case)
        after = Snapshot(repo, head, ignore_case=ignore_case)
        engines = ENGINES if args.engine == "both" else (args.engine,)
        results = {}
        for engine in engines:
            left = resolve(before, cwd, engine, args)
            right = resolve(after, cwd, engine, args)
            # Codex reports fixed candidate names. Claude imports retain the
            # lookup spelling, so match them by the same key as its resolver.
            path_key = before.path_key if engine == "claude" else str
            results[engine] = compare(left, right, args.diff, path_key=path_key)
    except FileNotFoundError:
        print("agent-rules-diff: Git is unavailable or the repository directory does not exist.", file=sys.stderr)
        return 2
    except (GitError, OSError, ValueError) as error:
        print("agent-rules-diff: " + printable(str(error)), file=sys.stderr)
        return 2

    incomplete = any(result["incomplete"] for result in results.values())
    lost = any(change["kind"] in {"lost", "truncated"} for result in results.values()
               for change in result["changes"])
    exit_code = 2 if incomplete else int(args.fail_on_loss and lost)
    report = {"schema_version": 1, "cwd": cwd, "base_input_commit": base, "base_commit": start, "head_commit": head,
              "merge_base": args.merge_base, "path_case": "insensitive" if ignore_case else "sensitive",
              "codex_bytes": args.codex_bytes,
              "codex_fallback": args.codex_fallback, "claude_mode": args.claude_mode,
              "engines": results, "exit_code": exit_code}
    print(json.dumps(report, ensure_ascii=True, indent=2) if args.json else render(report, args.all))
    return exit_code
