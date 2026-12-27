#!/usr/bin/env python3
"""Generate Starlight Markdown API reference pages from Mail RAG docstrings.

Reads ``src/mail_rag/*.py`` using only the standard library and writes one
Markdown page per module plus an index page into the output directory.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_URL = "https://github.com/averyfreeman/mail-rag/blob/main/src/mail_rag"

GROUPS: list[tuple[str, list[str]]] = [
    ("Gmail and local archive", ["gmail", "mailstore", "mimeparse"]),
    ("Search and embeddings", ["rag", "embeddings"]),
    ("Review actions", ["actions", "triage_actions"]),
    ("Application and database", ["cli", "config", "db", "codex", "web"]),
]

SECTION_HEADERS = {
    "Args",
    "Arguments",
    "Parameters",
    "Returns",
    "Yields",
    "Raises",
    "Attributes",
    "Note",
    "Notes",
    "Example",
    "Examples",
}


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = ast.unparse(node.args)
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return f"{prefix}{node.name}({args}){returns}:"


def _is_section_header(line: str) -> str | None:
    if line.startswith((" ", "\t")):
        return None
    stripped = line.strip()
    if stripped.endswith(":") and stripped[:-1] in SECTION_HEADERS:
        return stripped[:-1]
    return None


def _blocks(doc: str) -> list[tuple[str | None, list[str]]]:
    """Split a cleaned docstring into (section, lines) blocks."""
    blocks: list[tuple[str | None, list[str]]] = []
    current_section: str | None = None
    current_lines: list[str] = []
    for line in doc.splitlines():
        header = _is_section_header(line)
        if header is not None:
            if current_lines or current_section is not None:
                blocks.append((current_section, current_lines))
            current_section = header
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines or current_section is not None:
        blocks.append((current_section, current_lines))
    return blocks


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_entries(lines: list[str]) -> list[tuple[str, str]]:
    """Parse indented ``name: description`` entries from a section block."""
    entries: list[tuple[str, list[str]]] = []
    body = list(lines)
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    if not body:
        return []
    base = min(_indent(line) for line in body if line.strip())
    for line in body:
        if not line.strip():
            continue
        if _indent(line) <= base and ":" in line:
            name, _, rest = line.strip().partition(":")
            entries.append((name.strip(), [rest.strip()]))
        elif entries:
            entries[-1][1].append(line.strip())
        else:
            entries.append(("", [line.strip()]))
    return [(name, " ".join(part for part in rest if part)) for name, rest in entries]


def docstring_to_markdown(doc: str) -> str:
    """Convert a Google-style docstring to Markdown prose and lists."""
    out: list[str] = []
    for section, lines in _blocks(doc.strip()):
        if section is None:
            paragraph = " ".join(line.strip() for line in lines if line.strip())
            if paragraph:
                out.append(paragraph)
            continue
        if section in {"Args", "Arguments", "Parameters", "Attributes"}:
            out.append(f"**{section}:**\n")
            for name, description in _parse_entries(lines):
                if name:
                    out.append(f"- `{name}`: {description}")
                else:
                    out.append(f"- {description}")
        elif section == "Raises":
            out.append("**Raises:**\n")
            for name, description in _parse_entries(lines):
                if name:
                    out.append(f"- `{name}`: {description}")
                else:
                    out.append(f"- {description}")
        else:
            paragraph = " ".join(line.strip() for line in lines if line.strip())
            if paragraph:
                out.append(f"**{section}:** {paragraph}")
    return "\n\n".join(part.strip() for part in out if part.strip()).replace("``", "`")


def _source_url(filename: str, lineno: int) -> str:
    return f"{REPO_URL}/{filename}#L{lineno}"


def _class_markdown(node: ast.ClassDef, filename: str) -> list[str]:
    bases = ", ".join(ast.unparse(base) for base in node.bases)
    signature = f"class {node.name}" + (f"({bases})" if bases else "")
    parts = [
        f"## `{node.name}`",
        "",
        f"```python\n{signature}\n```",
        "",
        f"[Source]({_source_url(filename, node.lineno)})",
    ]
    doc = ast.get_docstring(node)
    if doc:
        parts += ["", docstring_to_markdown(doc)]
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
            item_doc = ast.get_docstring(item)
            if not item_doc:
                continue
            parts += [
                "",
                f"### `{node.name}.{item.name}`",
                "",
                f"```python\n{_signature(item)}\n```",
                "",
                f"[Source]({_source_url(filename, item.lineno)})",
                "",
                docstring_to_markdown(item_doc),
            ]
    return parts


def module_markdown(module_name: str, source: Path) -> tuple[str, str]:
    """Render one module page and return (title, markdown)."""
    rel_path = f"src/mail_rag/{source.name}"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    title = f"mail_rag.{module_name}"
    parts = [
        "---",
        f"title: {title}",
        f"description: API reference for {module_name}.py in Mail RAG.",
        "---",
        "",
        f"Generated from public docstrings in [`{rel_path}`]({REPO_URL}/{source.name}).",
        "",
    ]
    module_doc = ast.get_docstring(tree)
    if module_doc:
        parts += [docstring_to_markdown(module_doc), ""]
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            doc = ast.get_docstring(node)
            if not doc:
                continue
            parts += [
                f"## `{node.name}`",
                "",
                f"```python\n{_signature(node)}\n```",
                "",
                f"[Source]({_source_url(source.name, node.lineno)})",
                "",
                docstring_to_markdown(doc),
                "",
            ]
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            parts += _class_markdown(node, source.name) + [""]
    return title, "\n".join(parts).rstrip() + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} <source_dir> <output_dir>", file=sys.stderr)
        return 2
    source_dir = Path(argv[1])
    output_dir = Path(argv[2])
    output_dir.mkdir(parents=True, exist_ok=True)

    index_parts = [
        "---",
        "title: Python API reference",
        "description: Generated reference for public Mail RAG modules and callables.",
        "---",
        "",
        "This reference is generated from public Python docstrings by",
        "`docs-site/scripts/generate-reference.py` during the site build. Private",
        "names are omitted.",
        "",
    ]
    for group, modules in GROUPS:
        index_parts += [f"## {group}", ""]
        for module_name in modules:
            source = source_dir / f"{module_name}.py"
            if not source.exists():
                print(f"warning: missing module {source}", file=sys.stderr)
                continue
            title, markdown = module_markdown(module_name, source)
            (output_dir / f"{module_name}.md").write_text(markdown, encoding="utf-8")
            index_parts.append(f"- [{title}]({module_name}/)")
        index_parts.append("")
    (output_dir / "index.md").write_text("\n".join(index_parts).rstrip() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
