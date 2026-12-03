"""Bounded, project-only Claude Code startup instruction discovery.

Modelled from https://code.claude.com/docs/en/memory and the public
anthropics/claude-code mods/agents-md implementation (2026-12-03).
Only simple standalone Markdown imports are expanded; other context
transformations are reported explicitly as unresolved.
"""

import posixpath
import re

from .model import Rule, ancestor_dirs


MODES = (
    "claude-md-or-agents-md",
    "claude-md-and-agents-md",
    "claude-md",
    "managed-only",
)
CLAUDE_NAMES = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
AGENTS_NAMES = ("AGENTS.md", ".claude/AGENTS.md")
_MAX_BYTES = 4 * 1024 * 1024


def _path(directory, name):
    return f"{directory}/{name}" if directory else name


def _prose(text):
    """Conservatively detect context transformations we do not reproduce.

    Fenced blocks and simple inline code are excluded from import detection.
    A possible import is reported, never fetched or interpreted as a command.
    """
    prose = []
    fence = None
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not line[marker.end():].strip()):
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        prose.append(line)
    visible = "\n".join(prose)
    # A code span can cross lines. Only a run of exactly the same number of
    # backticks closes it; longer or shorter runs remain inside the span.
    runs = list(re.finditer(r"`+", visible))
    matching_runs = {}
    closing_by_index = {}
    for index in range(len(runs) - 1, -1, -1):
        width = len(runs[index][0])
        closing_by_index[index] = matching_runs.get(width)
        matching_runs[width] = index
    masked = list(visible)
    index = 0
    while index < len(runs):
        opening = runs[index]
        closing = closing_by_index[index]
        if closing is None:
            index += 1
            continue
        for offset in range(opening.start(), runs[closing].end()):
            if masked[offset] != "\n":
                masked[offset] = " "
        index = closing + 1
    return "".join(masked)


def _syntax_warnings(text):
    visible = _prose(text)
    warnings = []
    if re.search(r"(?<![\w@\\])@[^\s\"'`]+", visible):
        warnings.append("complex @ imports are not expanded")
    if "<!--" in visible:
        warnings.append("HTML comment removal is not modeled")
    return warnings


def _imports(text):
    """Support only an unquoted, space-free, standalone Markdown import."""
    found = []
    remaining = []
    for line in _prose(text).splitlines():
        match = re.fullmatch(r"\s*@([A-Za-z0-9_./-]+\.md)\s*", line)
        if match:
            found.append(match[1])
        else:
            remaining.append(line)
    return found, _syntax_warnings("\n".join(remaining))


def _empty_instruction(content):
    """Recognize blank or exclusively standalone block-comment content."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    text = re.sub(r"(?m)^ {0,3}<!--[\s\S]*?-->[ \t]*(?:\n|$)", "", text)
    return not text.strip()


def resolve(snapshot, cwd: str, *, mode: str = "claude-md-or-agents-md") -> list[Rule]:
    """Return startup candidates in repository-root-to-cwd order.

    Mode is explicit, not read from repository settings: Claude ignores that
    plugin option in project/local settings. Paths outside the Git snapshot,
    runtime settings, exclusions, and dynamic nested loading are out of scope.
    """
    if mode not in MODES:
        raise ValueError(f"Unsupported Claude instruction mode: {mode}")
    directories = list(ancestor_dirs(cwd))
    claude_paths = [
        _path(directory, name)
        for directory in directories
        for name in CLAUDE_NAMES
    ]
    entries = {path: snapshot.entry(path) for path in claude_paths}
    content_cache = {}

    def read_content(path):
        if path not in content_cache:
            content_cache[path] = snapshot.read(path)
        return content_cache[path]

    own_files = [p for p, e in entries.items() if e and e.kind == "file" and 0 < e.size <= _MAX_BYTES]
    if mode == "claude-md-or-agents-md":
        nonempty_files = []
        for path in own_files:
            try:
                empty = _empty_instruction(read_content(path))
            except ValueError:
                empty = False
            if not empty:
                nonempty_files.append(path)
        own_files = nonempty_files
    uncertain_files = [p for p, e in entries.items() if e and e.kind == "symlink"]
    linked_claude_dirs = [
        _path(directory, ".claude") for directory in directories
        if (entry := snapshot.entry(_path(directory, ".claude")))
        and entry.kind == "symlink"
    ]
    uncertain_files.extend(linked_claude_dirs)
    has_claude = bool(own_files)
    uncertain_fallback = not has_claude and bool(uncertain_files)
    cwd_prefix = snapshot.path_key(cwd.rstrip("/") + "/")
    records = {}
    children = {}
    claude_texts = set()

    def add(path, reason, *, is_agents=False, skip=None, uncertain=None, depth=0):
        entry = snapshot.entry(path)
        key = snapshot.path_key(path)
        if entry is None or key in records:
            return
        if skip:
            records[key] = Rule(path, "skipped", skip)
            return
        if uncertain:
            records[key] = Rule(path, "unresolved", uncertain)
            return
        if entry.kind != "file":
            status = "unresolved" if entry.kind == "symlink" else "skipped"
            explanation = (
                "Symlink target and runtime approval are not resolved"
                if status == "unresolved"
                else "Not a regular instruction file"
            )
            records[key] = Rule(path, status, explanation)
            return
        if entry.size > _MAX_BYTES:
            records[key] = Rule(path, "skipped", "Exceeds Claude's 4 MiB startup file limit")
            return
        if entry.size == 0:
            records[key] = Rule(path, "skipped", "Empty instruction file is not loaded")
            return
        try:
            content = read_content(path)
            text = content.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            records[key] = Rule(path, "unresolved", f"Instruction text cannot be modeled: {type(exc).__name__}")
            return
        if _empty_instruction(content):
            records[key] = Rule(path, "skipped", "Blank or comment-only instruction file is not loaded")
            return
        imports, warnings = _imports(text)
        trimmed = text.strip()
        if is_agents and not warnings and not imports and trimmed and trimmed in claude_texts:
            records[key] = Rule(path, "skipped", "Same trimmed content as an already loaded project Claude file")
            return
        if not is_agents and not warnings and trimmed:
            claude_texts.add(trimmed)
        records[key] = Rule(path, "unresolved" if warnings else "loaded",
                             reason + ("; " + "; ".join(warnings) if warnings else ""), content)
        for imported in imports:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), imported))
            outside_repo = target.startswith("../") or target == ".." or target.startswith("/")
            target_key = snapshot.path_key(target)
            outside_cwd = cwd not in ("", ".") and not target_key.startswith(cwd_prefix)
            if outside_repo or outside_cwd:
                warnings.append(f"import @{imported} requires external-path approval; not followed")
                continue
            if depth >= 4:
                # The runtime stops recursion after four hops; this is a known
                # omission, not an unknown outcome.
                continue
            if target_key in records:
                continue
            children.setdefault(key, []).append(target_key)
            if snapshot.entry(target) is None:
                records[target_key] = Rule(target, "unresolved", f"Imported by {path}; missing from Git snapshot")
                warnings.append(f"import @{imported} is missing from Git snapshot")
                continue
            add(target, f"Imported by {path}", is_agents=is_agents, depth=depth + 1)
            if records[target_key].status == "unresolved":
                warnings.append(f"import @{imported} is unresolved")
        if warnings:
            records[key] = Rule(path, "unresolved", reason + "; " + "; ".join(warnings), content)

    # The engine loads all Claude files before the AGENTS plugin applies its
    # text deduplication, including Claude files below an ancestor AGENTS file.
    for path in claude_paths:
        add(path, "Project instruction at session startup", skip=(
            "Project instructions excluded by managed-only mode"
            if mode == "managed-only" else None
        ))

    for directory in directories:
        for name in AGENTS_NAMES:
            skip = None
            uncertain = None
            if mode in ("claude-md", "managed-only"):
                skip = f"AGENTS.md excluded by {mode} mode"
            elif mode == "claude-md-or-agents-md" and has_claude:
                skip = f"Project Claude instruction {own_files[0]} takes precedence under the default mode"
            elif mode == "claude-md-or-agents-md" and uncertain_fallback:
                uncertain = "AGENTS fallback depends on a symlinked Claude instruction"
            add(_path(directory, name), "Project AGENTS instruction at session startup",
                is_agents=True, skip=skip, uncertain=uncertain)
        for name in ("AGENTS.override.md", "AGENTS.local.md", ".agents", ".claude/rules"):
            add(_path(directory, name), "", skip=(
                "Claude rules directory is outside this startup-file model"
                if name == ".claude/rules"
                else "Not a supported Claude startup instruction location"
            ))
    if mode != "managed-only":
        for path in linked_claude_dirs:
            add(path, "", uncertain="Symlinked .claude directory may contain startup instructions; not followed")

    # Report selected sources in actual per-directory context order, with
    # ignored entries afterward so they do not interrupt the loading chain.
    ordered = []
    def emit(key):
        if key not in records:
            return
        ordered.append(records.pop(key))
        for child in children.get(key, []):
            emit(child)

    for directory in directories:
        for name in CLAUDE_NAMES + AGENTS_NAMES:
            emit(snapshot.path_key(_path(directory, name)))
    ordered.extend(records.values())
    return ordered
