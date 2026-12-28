"""Check that docs/REQUIREMENTS.md and the test tags agree."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_GLOBS = (
    "host/tests/test_*.py",
    "server/tests/test_*.py",
    "tests/sil/test_*.py",
    "tools/test_*.py",
    "firmware/tests/test_*.c",
)
ID = re.compile(r"[A-Z]+-\d{3}")
ROW = re.compile(r"\|\s*([A-Z]+-\d+)\s*\|")
TAG = re.compile(r"\s*(?:#|//)\s*Verifies:\s*(.*?)\s*$")
TEST = re.compile(r"\s*(?:(?:async )?def|static void) test_\w+\(")
BENCH = re.compile(r"Bench: \[[^\]]+\]\([^)]+\)")
GAP = re.compile(r"Gap: \S.*")


def check(root: Path) -> tuple[list[str], int]:
    errors: list[str] = []
    requirements: dict[str, tuple[str, list[str]]] = {}
    document = root / "docs" / "REQUIREMENTS.md"
    for number, line in enumerate(document.read_text(encoding="utf-8").splitlines(), 1):
        if not ROW.match(line):
            continue
        where = f"docs/REQUIREMENTS.md:{number}"
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 4 or not ID.fullmatch(cells[0]) or not cells[1]:
            errors.append(f"{where}: malformed requirement row")
            continue
        requirement, _, status, verification = cells
        if requirement in requirements:
            errors.append(f"{where}: duplicate ID {requirement}")
            continue
        entries = [entry.strip() for entry in verification.split(";")]
        if status not in ("Implemented", "Planned"):
            errors.append(f"{where}: {requirement} has unknown status {status!r}")
        if not (status == "Planned" and entries == ["-"]):
            for entry in entries:
                if not (
                    entry == "Test" or BENCH.fullmatch(entry) or GAP.fullmatch(entry)
                ):
                    errors.append(
                        f"{where}: {requirement} has invalid verification {entry!r}"
                    )
        requirements[requirement] = (status, entries)
    if not requirements:
        errors.append("docs/REQUIREMENTS.md: no requirements found")

    tagged: set[str] = set()
    for pattern in TEST_GLOBS:
        for path in sorted(root.glob(pattern)):
            lines = path.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(lines):
                tag = TAG.match(line)
                if tag is None:
                    continue
                where = f"{path.relative_to(root).as_posix()}:{index + 1}"
                if index + 1 == len(lines) or not TEST.match(lines[index + 1]):
                    errors.append(f"{where}: tag is not directly above a test")
                    continue
                for requirement in re.split(r"\s*,\s*", tag[1]):
                    if requirement not in requirements:
                        errors.append(f"{where}: unknown requirement {requirement!r}")
                    tagged.add(requirement)

    for requirement, (status, entries) in requirements.items():
        if "Test" in entries and status == "Implemented" and requirement not in tagged:
            errors.append(f"{requirement}: lists Test but no test is tagged")
        if "Test" not in entries and requirement in tagged:
            errors.append(f"{requirement}: has a tagged test but does not list Test")
    return errors, len(requirements)


def main() -> int:
    errors, count = check(ROOT)
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print(f"{count} requirements checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
