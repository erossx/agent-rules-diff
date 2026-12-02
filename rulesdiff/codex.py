"""Project-only Codex startup instructions for a trusted POSIX Git repository.

Reference: openai/codex tag rust-v0.171.0-alpha.13.2, commit
ad9d659a8491fc5169a00dcf7b7e6ca8a87adf69, codex-rs/core/src/agents_md.rs.
The caller supplies the repository root and effective project-doc settings.
Global instructions, custom root markers, and multiple environments are outside
this resolver. Symlinks are reported rather than followed outside the snapshot.
Rule.content preserves the selected raw bytes; Codex decodes them with UTF-8
replacement *after* truncation, so callers must use errors="replace" for text.
"""

from .model import Rule, ancestor_dirs


# Rust str::trim uses Unicode White_Space, unlike Python str.strip which also
# removes the four information separators U+001C..U+001F.
_RUST_WHITESPACE = "\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"


def _filenames(fallback_names):
    names = ["AGENTS.override.md", "AGENTS.md"]
    for name in fallback_names:
        # Codex rejects path syntax for the executor's OS. These are its POSIX
        # checks; backslash and colon are legal filename characters on POSIX.
        if not isinstance(name, str):
            raise ValueError("fallback filenames must be strings")
        if not name or name in (".", "..") or "/" in name or "\0" in name:
            continue
        if name not in names:
            names.append(name)
    return names


def resolve(snapshot, cwd: str, *, budget: int = 32768, fallback_names=()) -> list[Rule]:
    """Resolve root-to-cwd candidates without executing or following repo files.

    Existing candidates are reported, including shadowed and non-file entries.
    The first regular file at each level wins even when empty. Its nonblank raw
    prefix consumes the shared byte budget; separators and user instructions do
    not. Unknown symlink targets make later budget-dependent results unresolved.
    """
    if not isinstance(budget, int) or isinstance(budget, bool) or budget < 0:
        raise ValueError("Codex byte budget must be a nonnegative integer")
    names = _filenames(fallback_names)
    rules = []
    remaining = budget
    budget_unknown = False
    for directory in ancestor_dirs(cwd):
        selected = None
        uncertain_selection = None
        for name in names:
            path = f"{directory}/{name}" if directory else name
            entry = snapshot.entry(path)
            if entry is None:
                continue
            if selected:
                rules.append(Rule(path, "skipped", f"Shadowed by higher-priority {selected} in the same directory."))
                continue
            if entry.kind not in ("file", "symlink"):
                rules.append(Rule(path, "skipped", "Not a regular instruction file."))
                continue
            if uncertain_selection:
                if remaining == 0 and not budget_unknown:
                    rules.append(Rule(path, "skipped", "Project instruction byte budget is exhausted; no content can load."))
                else:
                    rules.append(Rule(path, "unresolved", f"Selection depends on unresolved higher-priority symlink {uncertain_selection}."))
                continue
            if entry.kind == "symlink":
                if remaining == 0 and not budget_unknown:
                    rules.append(Rule(path, "skipped", "Project instruction byte budget is exhausted; no content can load."))
                else:
                    rules.append(Rule(path, "unresolved", "Codex follows symlinks; target type and content are outside this snapshot resolution."))
                    budget_unknown = True
                uncertain_selection = path
                continue
            selected = path
            if remaining == 0 and not budget_unknown:
                rules.append(Rule(path, "skipped", "Project instruction byte budget is exhausted."))
                continue
            if budget_unknown:
                rules.append(Rule(path, "unresolved", "Remaining project instruction budget depends on an earlier unresolved file."))
                continue
            try:
                data = snapshot.read(path, limit=remaining)
            except (OSError, ValueError) as error:
                rules.append(Rule(path, "unresolved", f"Could not read selected instruction file: {error}"))
                budget_unknown = True
                continue
            text = data.decode("utf-8", errors="replace")
            if not text.strip(_RUST_WHITESPACE):
                rules.append(Rule(path, "skipped", "Selected file has an empty or whitespace-only prefix; it masks lower-priority names but consumes no budget."))
                continue
            partial = entry.size > len(data)
            reason = (
                f"Loaded first {len(data)} of {entry.size} source bytes under the shared {budget}-byte budget."
                if partial else
                "Selected first regular candidate in this directory; loaded in root-to-cwd order."
            )
            if text.encode("utf-8") != data:
                reason += " Codex replaces invalid or split UTF-8 sequences with U+FFFD after byte truncation."
            rules.append(Rule(path, "partial" if partial else "loaded", reason, data))
            remaining -= len(data)
    return rules
