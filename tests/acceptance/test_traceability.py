"""references/ACCEPTANCE.md must only cite tests that exist (SPEC §9 traceability)."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLES = [ROOT / "references" / "ACCEPTANCE.md", ROOT / "references" / "ACCEPTANCE_ko.md"]
# `path/to/test_file.py::name[param]` or, in the same cell, `::name` for the last file.
CITATION = re.compile(r"`(?P<file>[\w/]+\.py)?::(?P<name>\w+)(?:\[[^\]]*\])?`")


def defined_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }


def citations(table: Path) -> list[tuple[str, str]]:
    found = []
    for line in table.read_text("utf-8").splitlines():
        if not line.startswith("|"):
            continue
        for cell in line.split("|"):
            current = None
            for match in CITATION.finditer(cell):
                current = match["file"] or current
                assert current, f"{table.name}: `::{match['name']}` has no file before it"
                found.append((current, match["name"]))
    return found


def test_every_cited_test_exists():
    for table in TABLES:
        cited = citations(table)
        assert len(cited) > 50, table
        missing = [
            f"{file}::{name}"
            for file, name in cited
            if not (ROOT / "tests" / file).is_file()
            or name not in defined_names(ROOT / "tests" / file)
        ]
        assert missing == [], f"{table.name} cites tests that do not exist: {missing}"


def test_every_criterion_has_a_section():
    for table in TABLES:
        headings = re.findall(r"^## (\d+)\. ", table.read_text("utf-8"), flags=re.M)
        assert headings == [str(n) for n in range(1, 15)], table
