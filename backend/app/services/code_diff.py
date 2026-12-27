from dataclasses import dataclass
from difflib import unified_diff


@dataclass(frozen=True)
class CodeDiff:
    file_path: str
    unified_diff: str
    added_lines: list[str]
    removed_lines: list[str]


def generate_code_diff(
    file_path: str,
    original_code: str,
    suggested_code: str,
) -> CodeDiff:
    diff_lines = list(
        unified_diff(
            original_code.splitlines(),
            suggested_code.splitlines(),
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
            lineterm="",
        )
    )
    added_lines = [
        line[1:]
        for line in diff_lines
        if line.startswith("+") and not line.startswith("+++")
    ]
    removed_lines = [
        line[1:]
        for line in diff_lines
        if line.startswith("-") and not line.startswith("---")
    ]
    return CodeDiff(
        file_path=file_path,
        unified_diff="\n".join(diff_lines),
        added_lines=added_lines,
        removed_lines=removed_lines,
    )
