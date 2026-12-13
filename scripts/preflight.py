#!/usr/bin/env python3
"""Preflight: check the skill package itself before any case budget is spent.

Verifies: SKILL.md frontmatter (name/description), text-only files,
platform limits (<=50 files, <=500KB each, <=2MB total), scripts compile,
JSON resources parse, GITHUB_URL.txt shape. Exit 1 on any failure.
"""
import json
import py_compile
import sys
from pathlib import Path

ALLOWED = {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".tex",
           ".py", ".sh", ".js", ".html", ".css", ".svg", ""}


def main(root="."):
    root = Path(root)
    problems, files, total = [], [], 0
    for p in sorted(root.rglob("*")):
        if p.is_dir() or "__pycache__" in p.parts:
            continue
        files.append(p)
        total += p.stat().st_size
        if p.suffix.lower() not in ALLOWED:
            problems.append(f"non-text file: {p}")
        if p.stat().st_size > 500_000:
            problems.append(f"file >500KB: {p}")
        if p.suffix == ".json":
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception as e:  # noqa: BLE001
                problems.append(f"bad JSON {p}: {e}")
        if p.suffix == ".py":
            try:
                # compile() not py_compile: must not write __pycache__/.pyc
                # into the text-only submission package
                compile(p.read_text(encoding="utf-8"), str(p), "exec")
            except Exception as e:  # noqa: BLE001
                problems.append(f"py compile fail {p}: {e}")
    if len(files) > 50:
        problems.append(f"{len(files)} files > 50 limit")
    if total > 2_000_000:
        problems.append(f"total {total} bytes > 2MB limit")
    skill = root / "SKILL.md"
    if not skill.exists():
        problems.append("SKILL.md missing")
    else:
        head = skill.read_text(encoding="utf-8")[:2000]
        if not head.startswith("---") or "name:" not in head or "description:" not in head:
            problems.append("SKILL.md frontmatter lacks name/description")
    gh = root / "GITHUB_URL.txt"
    if gh.exists():
        first = gh.read_text(encoding="utf-8").strip().splitlines()[0]
        if not first.startswith("https://github.com/"):
            problems.append(f"GITHUB_URL.txt first line not a GitHub URL: {first}")
    print(f"files={len(files)} total_bytes={total}")
    for p in problems:
        print("FAIL", p)
    print("PREFLIGHT", "FAIL" if problems else "PASS")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
