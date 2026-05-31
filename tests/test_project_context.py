"""Tests for project-context core modules.

These exercise the real logic (scanner, context manager, graph query, diff)
against a temporary project tree — no MCP transport needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from project_context.context_manager import ContextManager
from project_context.graph_query import extract_identifier, query as graph_query
from project_context.scanner import Scanner
from project_context.server import _format_diff


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """A small Python project with a class, methods, calls, imports, and an
    ignored directory."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "auth.py").write_text(
        "class AuthService:\n"
        "    def verify_token(self, t):\n"
        "        return check(t)\n"
        "def check(t):\n"
        "    return True\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "main.py").write_text(
        "from src import auth\n"
        "def handle_request():\n"
        "    return auth.verify_token(1)\n",
        encoding="utf-8",
    )
    (tmp_path / ".gitignore").write_text("ignored/\n*.tmp\n", encoding="utf-8")
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored" / "skip.py").write_text("def nope():\n    pass\n", encoding="utf-8")
    return tmp_path


def _scan(root: Path):
    cm = ContextManager(root)
    cm.bootstrap()
    g, h, stats = Scanner(root).scan(cm.read_hashes(), cm.read_graph())
    cm.write_graph(g, h)
    return cm, g, stats


# ---------------------------------------------------------------------------
# scanner
# ---------------------------------------------------------------------------


def test_scan_creates_all_files(project: Path):
    cm, _, _ = _scan(project)
    d = project / ".project-context"
    for name in (
        "graph.json",
        "hashes.json",
        "context.md",
        "decisions.md",
        "todos.md",
        "sessions.jsonl",
        ".gitignore",
        ".gitattributes",
    ):
        assert (d / name).exists(), f"missing {name}"
    # graph_prev.json is the snapshot-before-overwrite — only after a 2nd scan
    assert not (d / "graph_prev.json").exists()
    g2, h2, _ = Scanner(project).scan(cm.read_hashes(), cm.read_graph())
    cm.write_graph(g2, h2)
    assert (d / "graph_prev.json").exists()


def test_sha256_cache_skips_unchanged(project: Path):
    cm, _, stats1 = _scan(project)
    assert stats1["files_scanned"] == 2
    assert stats1["files_skipped"] == 0
    # second scan: nothing changed -> everything skipped
    g2, h2, stats2 = Scanner(project).scan(cm.read_hashes(), cm.read_graph())
    assert stats2["files_scanned"] == 0
    assert stats2["files_skipped"] == 2


def test_changed_file_is_rescanned(project: Path):
    cm, _, _ = _scan(project)
    (project / "src" / "auth.py").write_text("def only_one():\n    pass\n", encoding="utf-8")
    g2, h2, stats2 = Scanner(project).scan(cm.read_hashes(), cm.read_graph())
    assert stats2["files_scanned"] == 1
    assert stats2["files_skipped"] == 1


def test_gitignore_respected(project: Path):
    _, g, _ = _scan(project)
    assert not any("ignored" in n["id"] for n in g["nodes"])


def test_always_skip_dirs(tmp_path: Path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("function f(){}", encoding="utf-8")
    (tmp_path / "app.py").write_text("def a():\n    pass\n", encoding="utf-8")
    _, g, _ = _scan(tmp_path)
    assert not any("node_modules" in n["id"] for n in g["nodes"])
    assert any(n["id"] == "app.py" for n in g["nodes"])


def test_nodes_include_class_function_method(project: Path):
    _, g, _ = _scan(project)
    ids = {n["id"] for n in g["nodes"]}
    assert "src/auth.py" in ids
    assert "src/auth.py::AuthService" in ids
    assert "src/auth.py::AuthService.verify_token" in ids
    assert "src/auth.py::check" in ids


def test_call_edges_resolved_to_method(project: Path):
    _, g, _ = _scan(project)
    calls = {(e["from"], e["to"]) for e in g["edges"] if e["type"] == "call"}
    assert ("src/main.py::handle_request", "src/auth.py::AuthService.verify_token") in calls


def test_regex_fallback_language(tmp_path: Path):
    (tmp_path / "m.go").write_text(
        "package main\nimport \"fmt\"\ntype Server struct{}\nfunc Run() {}\n", encoding="utf-8"
    )
    _, g, _ = _scan(tmp_path)
    ids = {n["id"] for n in g["nodes"]}
    assert "m.go::Run" in ids
    assert "m.go::Server" in ids


# ---------------------------------------------------------------------------
# context manager
# ---------------------------------------------------------------------------


def test_get_context_before_init(tmp_path: Path):
    cm = ContextManager(tmp_path)
    assert "Run scan_project first" in cm.get_context_package()


def test_write_context_merges_not_overwrites(project: Path):
    cm, _, _ = _scan(project)
    cm.write_context("## Overview\nFirst.\n", "claude-opus-4-8")
    cm.write_context("## Overview\nSecond.\n", "gpt-4o")
    text = (project / ".project-context" / "context.md").read_text(encoding="utf-8")
    assert "First." in text and "Second." in text
    assert "claude-opus-4-8" in text and "gpt-4o" in text


def test_context_capped_at_12000_chars(project: Path):
    cm, _, _ = _scan(project)
    cm.write_context("X" * 50000, "m")
    pkg = cm.get_context_package()
    assert len(pkg) <= 12000 + 100  # truncation note slack


def test_log_decision_appends(project: Path):
    cm, _, _ = _scan(project)
    cm.log_decision("Use JWT", "stateless", ["src/auth.py"], "redis rejected", "m")
    text = (project / ".project-context" / "decisions.md").read_text(encoding="utf-8")
    assert "**Decision:** Use JWT" in text
    assert "redis rejected" in text


def test_update_todos_add_and_complete(project: Path):
    cm, _, _ = _scan(project)
    cm.update_todos(["fix rate limit", "add tests"], [], "m")
    cm.update_todos([], ["fix rate limit"], "gpt-4o")
    text = (project / ".project-context" / "todos.md").read_text(encoding="utf-8")
    assert "- [ ] add tests" in text
    assert "- [x] fix rate limit" in text
    assert "by gpt-4o" in text


def test_sessions_are_append_only(project: Path):
    cm, _, _ = _scan(project)
    cm.log_session("m1", ["a.py"], "first")
    cm.log_session("m2", ["b.py"], "second")
    lines = [l for l in (project / ".project-context" / "sessions.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 2
    parsed = [json.loads(l) for l in lines]
    assert parsed[0]["model"] == "m1"
    assert parsed[1]["summary"] == "second"


# ---------------------------------------------------------------------------
# graph query
# ---------------------------------------------------------------------------


def test_query_calls(project: Path):
    _, g, _ = _scan(project)
    out = graph_query(g, "what calls verify_token?")
    assert "handle_request" in out


def test_query_imports(project: Path):
    _, g, _ = _scan(project)
    out = graph_query(g, "what does src/main.py import?")
    assert "src" in out


def test_query_functions(project: Path):
    _, g, _ = _scan(project)
    out = graph_query(g, "what functions are in auth.py?")
    assert "verify_token" in out


def test_query_communities(project: Path):
    _, g, _ = _scan(project)
    out = graph_query(g, "show communities")
    assert "auth.py" in out


def test_query_unparseable(project: Path):
    _, g, _ = _scan(project)
    out = graph_query(g, "make me a sandwich")
    assert "Could not parse" in out


@pytest.mark.parametrize(
    "q,expected",
    [
        ("what calls 'verify_token'?", "verify_token"),
        ("what does src/main.py import", "src/main.py"),
        ("functions in auth.py", "auth.py"),
    ],
)
def test_extract_identifier(q, expected):
    assert extract_identifier(q) == expected


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------


def test_diff_detects_added_file(project: Path):
    cm, _, _ = _scan(project)
    (project / "src" / "new.py").write_text("def brand_new():\n    pass\n", encoding="utf-8")
    g2, h2, _ = Scanner(project).scan(cm.read_hashes(), cm.read_graph())
    cm.write_graph(g2, h2)
    out = _format_diff(cm.read_graph_prev(), cm.read_graph())
    assert "src/new.py" in out
    assert "brand_new" in out


def test_diff_no_changes(project: Path):
    cm, _, _ = _scan(project)
    g2, h2, _ = Scanner(project).scan(cm.read_hashes(), cm.read_graph())
    cm.write_graph(g2, h2)
    out = _format_diff(cm.read_graph_prev(), cm.read_graph())
    assert "No structural changes" in out
