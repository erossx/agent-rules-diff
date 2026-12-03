"""The inputs and results shared by the two instruction resolvers."""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Rule:
    path: str
    status: str
    reason: str
    content: bytes = b""
    source_path: Optional[str] = None


def ancestor_dirs(cwd: str):
    """Yield the Git root, followed by each directory through cwd."""
    yield ""
    if cwd != ".":
        parts = cwd.split("/")
        for index in range(1, len(parts) + 1):
            yield "/".join(parts[:index])
