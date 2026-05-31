"""project-context MCP server — stdio transport, 8 tools + 2 prompts.

Every tool returns a string (never raises) so the MCP client always gets a
response. All storage is plain files under <project>/.project-context/.
"""

from __future__ import annotations

import json
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .context_manager import ContextManager
from .graph_query import query as graph_query
from .prompts import SESSION_END_TEMPLATE, SESSION_START_TEMPLATE
from .scanner import Scanner

mcp = FastMCP("project-context")


def _err(msg: str) -> str:
    return f"ERROR: {msg}"


def _valid_root(path: str) -> Path | None:
    try:
        p = Path(path).expanduser().resolve()
    except Exception:
        return None
    if not p.exists() or not p.is_dir():
        return None
    return p


# ---------------------------------------------------------------------------
# Tool 1: scan_project
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Scans a project directory and builds or refreshes the structural "
        "knowledge graph in .project-context/graph.json. Uses SHA256 hashing to "
        "skip unchanged files — safe and fast to call at any time. Call this at "
        "the start of any session on a new or updated project. Returns a summary "
        "of what was scanned."
    )
)
def scan_project(path: str) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    try:
        cm = ContextManager(root)
        first_run = not cm.exists()
        cm.bootstrap()  # ensures folder + empty templates exist

        old_hashes = cm.read_hashes()
        prev_graph = cm.read_graph()
        scanner = Scanner(root)
        graph, hashes, stats = scanner.scan(old_hashes, prev_graph)
        cm.write_graph(graph, hashes)

        note = " (initialized .project-context/)" if first_run else ""
        return (
            f"Scan complete{note}. "
            f"files_scanned={stats['files_scanned']}, "
            f"files_skipped={stats['files_skipped']}, "
            f"nodes={stats['nodes']}, edges={stats['edges']}, "
            f"communities={stats['communities']}."
        )
    except Exception as e:  # never raise out of a tool
        return _err(f"scan_project failed: {e}")


# ---------------------------------------------------------------------------
# Tool 2: get_context
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Returns the full project context package from .project-context/ — "
        "including architecture summary, decision log, active todos, and recent "
        "session history. Call this at the very start of every session before "
        "doing any work. It primes you with everything previous AI sessions have "
        "learned about this project. Capped at 3000 tokens total for context "
        "window efficiency."
    )
)
def get_context(path: str) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    try:
        return ContextManager(root).get_context_package()
    except Exception as e:
        return _err(f"get_context failed: {e}")


# ---------------------------------------------------------------------------
# Tool 3: write_context
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Updates the project context summary in .project-context/context.md with "
        "your current understanding of the project. Call this during or after a "
        "session whenever you have learned something meaningful about the project "
        "architecture, patterns, or conventions. Do NOT call this for trivial "
        "changes. The content you write will be read by future AI sessions — "
        "write it as if briefing a new engineer. Your model name is automatically "
        "tagged."
    )
)
def write_context(path: str, content: str, model: str) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    if not content or not content.strip():
        return _err("content is empty.")
    try:
        cm = ContextManager(root)
        cm.bootstrap()
        return cm.write_context(content, model or "unknown-model")
    except Exception as e:
        return _err(f"write_context failed: {e}")


# ---------------------------------------------------------------------------
# Tool 4: log_decision
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Appends a structured architectural decision entry to "
        ".project-context/decisions.md. Call this whenever you make a meaningful "
        "architectural or design decision during a session — choosing a library, "
        "changing a data structure, deciding on an API design, rejecting an "
        "approach. These logs help future AI sessions understand WHY the code is "
        "the way it is, not just what it does."
    )
)
def log_decision(
    path: str,
    decision: str,
    reason: str,
    files_affected: list[str] | None = None,
    alternatives_considered: str = "",
    model: str = "unknown-model",
) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    if not decision or not decision.strip():
        return _err("decision is empty.")
    try:
        cm = ContextManager(root)
        cm.bootstrap()
        return cm.log_decision(
            decision.strip(),
            (reason or "").strip(),
            files_affected or [],
            (alternatives_considered or "").strip(),
            model or "unknown-model",
        )
    except Exception as e:
        return _err(f"log_decision failed: {e}")


# ---------------------------------------------------------------------------
# Tool 5: update_todos
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Updates the active task list in .project-context/todos.md. Pass new todo "
        "items to add and a list of items you completed this session. Call this at "
        "the end of every session. This keeps a living task list that persists "
        "across all AI sessions and model switches."
    )
)
def update_todos(
    path: str,
    add: list[str] | None = None,
    done: list[str] | None = None,
    model: str = "unknown-model",
) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    try:
        cm = ContextManager(root)
        cm.bootstrap()
        return cm.update_todos(add or [], done or [], model or "unknown-model")
    except Exception as e:
        return _err(f"update_todos failed: {e}")


# ---------------------------------------------------------------------------
# Tool 6: query_graph
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Answers structural questions about the project codebase by querying the "
        "knowledge graph in graph.json. Use this to understand relationships "
        "between files and functions without reading raw source files. Example "
        "questions: 'what calls verify_token?', 'what does auth.py import?', "
        "'what are the largest files?', 'show me the auth community', 'what "
        "functions are in main.py?'"
    )
)
def query_graph(path: str, question: str) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    try:
        cm = ContextManager(root)
        graph = cm.read_graph()
        if graph is None:
            return "No graph found. Run scan_project first."
        return graph_query(graph, question or "")
    except Exception as e:
        return _err(f"query_graph failed: {e}")


# ---------------------------------------------------------------------------
# Tool 7: log_session
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Appends a session summary entry to .project-context/sessions.jsonl. Call "
        "this at the very end of every session, after updating context and todos. "
        "Pass the list of files you touched and a 1-3 sentence summary of what was "
        "accomplished. This creates a permanent audit trail of all AI work on the "
        "project."
    )
)
def log_session(
    path: str,
    model: str,
    files_touched: list[str] | None = None,
    summary: str = "",
) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    try:
        cm = ContextManager(root)
        cm.bootstrap()
        return cm.log_session(model or "unknown-model", files_touched or [], summary or "")
    except Exception as e:
        return _err(f"log_session failed: {e}")


# ---------------------------------------------------------------------------
# Tool 8: diff_graph
# ---------------------------------------------------------------------------


@mcp.tool(
    description=(
        "Shows what changed in the project structure since the last scan — new "
        "files added, files deleted, functions added or removed, imports changed. "
        "Call this at session start if the project was scanned before, to quickly "
        "understand what changed since the last AI session worked on it."
    )
)
def diff_graph(path: str) -> str:
    root = _valid_root(path)
    if root is None:
        return _err(f"Path does not exist or is not a directory: {path}")
    try:
        cm = ContextManager(root)
        cur = cm.read_graph()
        prev = cm.read_graph_prev()
        if cur is None:
            return "No current graph. Run scan_project first."
        if prev is None:
            return "No previous scan to diff against. Run scan_project first."
        return _format_diff(prev, cur)
    except Exception as e:
        return _err(f"diff_graph failed: {e}")


def _format_diff(prev: dict, cur: dict) -> str:
    prev_nodes = {n["id"] for n in prev.get("nodes", [])}
    cur_nodes = {n["id"] for n in cur.get("nodes", [])}
    added_nodes = sorted(cur_nodes - prev_nodes)
    removed_nodes = sorted(prev_nodes - cur_nodes)

    def _ekey(e):
        return (e["from"], e["to"], e["type"])

    prev_edges = {_ekey(e) for e in prev.get("edges", [])}
    cur_edges = {_ekey(e) for e in cur.get("edges", [])}
    added_edges = sorted(cur_edges - prev_edges)
    removed_edges = sorted(prev_edges - cur_edges)

    def _split(ids, ntype):
        return [i for i in ids if _node_type(cur if ntype == "added" else prev, i)]

    lines = ["# Structural diff since last scan", ""]

    def _bucket(title, ids):
        files = [i for i in ids if "::" not in i]
        funcs = [i for i in ids if "::" in i]
        lines.append(f"## {title}")
        lines.append(f"Files ({len(files)}): {files if files else 'none'}")
        lines.append(f"Functions/classes ({len(funcs)}): {funcs if funcs else 'none'}")
        lines.append("")

    _bucket("Added nodes", added_nodes)
    _bucket("Removed nodes", removed_nodes)

    lines.append(f"## Edges added ({len(added_edges)})")
    lines.append("\n".join(f"+ {a} --{t}--> {b}" for a, b, t in added_edges[:50]) or "none")
    lines.append("")
    lines.append(f"## Edges removed ({len(removed_edges)})")
    lines.append("\n".join(f"- {a} --{t}--> {b}" for a, b, t in removed_edges[:50]) or "none")

    if not (added_nodes or removed_nodes or added_edges or removed_edges):
        return "No structural changes since the last scan."
    return "\n".join(lines)


def _node_type(graph: dict, node_id: str) -> str:
    for n in graph.get("nodes", []):
        if n["id"] == node_id:
            return n.get("type", "")
    return ""


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


@mcp.prompt(
    description=(
        "Use this at the start of every working session. It will load all project "
        "context and give you a structured briefing before you start work."
    )
)
def session_start(path: str) -> str:
    return SESSION_START_TEMPLATE.format(path=path)


@mcp.prompt(
    description=(
        "Use this at the end of every working session. It will guide you to write "
        "back all context so the next AI session starts with full knowledge of "
        "what you did."
    )
)
def session_end(path: str, model: str) -> str:
    return SESSION_END_TEMPLATE.format(path=path, model=model)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
