"""Scanner: walk a project, parse code, build the structural knowledge graph.

Uses tree-sitter for Python / JavaScript / TypeScript when the grammars are
installed. Falls back to regex extraction for everything else (and for the
tree-sitter languages if the grammar import fails). No network, no DB.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
from collections import defaultdict, deque
from pathlib import Path

# ---------------------------------------------------------------------------
# tree-sitter setup (optional — degrade gracefully to regex if unavailable)
# ---------------------------------------------------------------------------

_TS_LANGS: dict[str, object] = {}

try:  # pragma: no cover - import wiring
    from tree_sitter import Language, Parser

    try:
        import tree_sitter_python as _tspy

        _TS_LANGS["python"] = Language(_tspy.language())
    except Exception:
        pass

    try:
        import tree_sitter_javascript as _tsjs

        _TS_LANGS["javascript"] = Language(_tsjs.language())
    except Exception:
        pass

    try:
        import tree_sitter_typescript as _tsts

        _TS_LANGS["typescript"] = Language(_tsts.language_typescript())
        _TS_LANGS["tsx"] = Language(_tsts.language_tsx())
    except Exception:
        pass

    _HAVE_TS = True
except Exception:  # tree_sitter not installed at all
    Parser = None  # type: ignore
    _HAVE_TS = False


# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

ALWAYS_SKIP_DIRS = {
    "node_modules",
    "__pycache__",
    ".git",
    "dist",
    "build",
    "venv",
    ".venv",
    ".project-context",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
}

ALWAYS_SKIP_GLOBS = ["*.pyc", "*.min.js", "*.lock"]

EXT_LANG = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".cs": "csharp",
    ".java": "java",
}

# languages handled with regex fallback
REGEX_FUNC = {
    "go": re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(", re.M),
    "rust": re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)", re.M),
    "csharp": re.compile(
        r"^\s*(?:public|private|protected|internal|static|\s)+[\w<>\[\],\s]+?\s+([A-Za-z_]\w*)\s*\([^)]*\)\s*\{",
        re.M,
    ),
    "java": re.compile(
        r"^\s*(?:public|private|protected|static|final|abstract|\s)+[\w<>\[\],\s]+?\s+([A-Za-z_]\w*)\s*\([^)]*\)\s*\{",
        re.M,
    ),
}
REGEX_CLASS = {
    "go": re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+struct", re.M),
    "rust": re.compile(r"^\s*(?:pub\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)", re.M),
    "csharp": re.compile(r"^\s*(?:public|internal|abstract|sealed|\s)*\s*(?:class|interface|struct|enum)\s+([A-Za-z_]\w*)", re.M),
    "java": re.compile(r"^\s*(?:public|abstract|final|\s)*\s*(?:class|interface|enum)\s+([A-Za-z_]\w*)", re.M),
}
REGEX_IMPORT = {
    "go": re.compile(r'import\s+(?:\(\s*([\s\S]*?)\)|"([^"]+)")'),
    "rust": re.compile(r"^\s*use\s+([A-Za-z_][\w:]*)", re.M),
    "csharp": re.compile(r"^\s*using\s+(?:static\s+)?([A-Za-z_][\w.]*)\s*;", re.M),
    "java": re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z_][\w.]*)\s*;", re.M),
}


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# .gitignore parsing (manual, no external library)
# ---------------------------------------------------------------------------


def _load_gitignore(root: Path) -> list[str]:
    gi = root / ".gitignore"
    if not gi.exists():
        return []
    patterns: list[str] = []
    for raw in gi.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!"):  # negation unsupported — ignore
            continue
        patterns.append(line.rstrip("/"))
    return patterns


def _gitignored(rel: str, patterns: list[str]) -> bool:
    rel = rel.replace("\\", "/")
    parts = rel.split("/")
    for pat in patterns:
        p = pat.replace("\\", "/").lstrip("/")
        if fnmatch.fnmatch(rel, p):
            return True
        # match against any path segment (gitignore matches at any depth)
        if "/" not in p and any(fnmatch.fnmatch(seg, p) for seg in parts):
            return True
        if fnmatch.fnmatch(rel, p + "/*") or rel == p:
            return True
    return False


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


class Scanner:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    # -- file selection ----------------------------------------------------

    def _iter_code_files(self):
        patterns = _load_gitignore(self.root)
        for path in self.root.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in EXT_LANG:
                continue
            rel_parts = path.relative_to(self.root).parts
            if any(seg in ALWAYS_SKIP_DIRS for seg in rel_parts):
                continue
            if any(fnmatch.fnmatch(path.name, g) for g in ALWAYS_SKIP_GLOBS):
                continue
            rel = str(path.relative_to(self.root)).replace("\\", "/")
            if _gitignored(rel, patterns):
                continue
            yield path, rel

    # -- main entry --------------------------------------------------------

    def scan(self, old_hashes: dict, prev_graph: dict | None):
        """Return (graph, hashes, stats). Reuses prev_graph nodes/edges for
        files whose hash is unchanged so re-scans are cheap."""
        prev_nodes_by_file: dict[str, list[dict]] = defaultdict(list)
        prev_edges_by_file: dict[str, list[dict]] = defaultdict(list)
        if prev_graph:
            for n in prev_graph.get("nodes", []):
                f = n.get("file") if n.get("type") != "file" else n.get("id")
                if f:
                    prev_nodes_by_file[f].append(n)
            for e in prev_graph.get("edges", []):
                src = e["from"].split("::", 1)[0]
                prev_edges_by_file[src].append(e)

        new_hashes: dict[str, str] = {}
        nodes: list[dict] = []
        edges: list[dict] = []
        defined_funcs: dict[str, str] = {}  # bare name -> node id (last wins)
        scanned = skipped = 0

        present_files: list[tuple[Path, str]] = list(self._iter_code_files())
        present_rel = {rel for _, rel in present_files}

        for path, rel in present_files:
            try:
                h = file_hash(path)
            except OSError:
                continue
            new_hashes[rel] = h
            lang = EXT_LANG[path.suffix]

            if old_hashes.get(rel) == h and rel in prev_nodes_by_file:
                # unchanged — reuse previous nodes/edges
                skipped += 1
                for n in prev_nodes_by_file[rel]:
                    nodes.append(n)
                for e in prev_edges_by_file[rel]:
                    edges.append(e)
                continue

            scanned += 1
            try:
                src = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                src = ""
            file_lang = "python" if lang == "python" else lang
            file_nodes, file_edges = self._parse_file(rel, file_lang, src)
            nodes.extend(file_nodes)
            edges.extend(file_edges)

        # rebuild the name index from the final node set so call resolution
        # also matches methods by their short name (file::Class.method -> method).
        defined_funcs = {}
        for n in nodes:
            if n.get("type") == "function":
                qualified = n["id"].split("::", 1)[1] if "::" in n["id"] else n["id"]
                defined_funcs.setdefault(qualified, n["id"])
                defined_funcs.setdefault(qualified.split(".")[-1], n["id"])

        # resolve call edges: any edge with type "call" whose target is a bare
        # name gets rewritten to the matching function node id if known.
        resolved_edges = []
        for e in edges:
            if e["type"] == "call" and "::" not in e["to"]:
                target = defined_funcs.get(e["to"])
                if target and target != e["from"]:
                    resolved_edges.append({"from": e["from"], "to": target, "type": "call"})
                # drop unresolved calls to external/builtin names
            else:
                resolved_edges.append(e)
        edges = _dedupe_edges(resolved_edges)

        # file node hashes
        for n in nodes:
            if n.get("type") == "file":
                n["hash"] = new_hashes.get(n["id"], n.get("hash", ""))

        communities = self._detect_communities(present_rel, edges)

        from datetime import datetime, timezone

        graph = {
            "version": 1,
            "scanned_at": datetime.now(timezone.utc).isoformat(),
            "root": str(self.root),
            "nodes": nodes,
            "edges": edges,
            "communities": communities,
        }
        stats = {
            "files_scanned": scanned,
            "files_skipped": skipped,
            "nodes": len(nodes),
            "edges": len(edges),
            "communities": len(communities),
        }
        return graph, new_hashes, stats

    # -- parsing -----------------------------------------------------------

    def _parse_file(self, rel: str, lang: str, src: str):
        nodes: list[dict] = [{"id": rel, "type": "file", "language": lang, "hash": ""}]
        edges: list[dict] = []

        ts_lang = _TS_LANGS.get(lang)
        if ts_lang is not None and _HAVE_TS:
            try:
                self._parse_treesitter(rel, lang, src, ts_lang, nodes, edges)
                return nodes, edges
            except Exception:
                pass  # fall through to regex

        self._parse_regex(rel, lang, src, nodes, edges)
        return nodes, edges

    def _parse_treesitter(self, rel, lang, src, ts_lang, nodes, edges):
        parser = Parser(ts_lang)
        tree = parser.parse(src.encode("utf-8"))
        root = tree.root_node
        src_bytes = src.encode("utf-8")

        def text(node) -> str:
            return src_bytes[node.start_byte : node.end_byte].decode("utf-8", "ignore")

        func_types = {
            "function_definition",
            "function_declaration",
            "method_definition",
            "generator_function_declaration",
        }
        class_types = {"class_definition", "class_declaration"}
        import_types = {
            "import_statement",
            "import_from_statement",
            "import_declaration",
        }

        # top-level defs + imports + nested call extraction
        def name_of(node):
            n = node.child_by_field_name("name")
            if n is not None:
                return text(n)
            for c in node.children:
                if c.type in ("identifier", "type_identifier"):
                    return text(c)
            return None

        # walk for top-level functions/classes and imports
        def walk_top(node, depth=0):
            for child in node.named_children:
                if child.type in func_types and depth == 0:
                    nm = name_of(child)
                    if nm:
                        fid = f"{rel}::{nm}"
                        nodes.append({"id": fid, "type": "function", "file": rel, "line": child.start_point[0] + 1})
                        self._extract_calls(child, fid, edges, text)
                elif child.type in class_types and depth == 0:
                    nm = name_of(child)
                    if nm:
                        cid = f"{rel}::{nm}"
                        nodes.append({"id": cid, "type": "class", "file": rel, "line": child.start_point[0] + 1})
                        # methods inside the class -> functions
                        body = child.child_by_field_name("body")
                        if body is not None:
                            for m in body.named_children:
                                if m.type in func_types:
                                    mn = name_of(m)
                                    if mn:
                                        mid = f"{rel}::{nm}.{mn}"
                                        nodes.append({"id": mid, "type": "function", "file": rel, "line": m.start_point[0] + 1})
                                        self._extract_calls(m, mid, edges, text)
                elif child.type in import_types:
                    for mod in self._imports_from_node(child, text):
                        to = self._resolve_import(mod) or mod
                        edges.append({"from": rel, "to": to, "type": "import"})
                elif child.type in ("expression_statement", "export_statement", "lexical_declaration"):
                    walk_top(child, depth)  # unwrap wrappers, keep depth

        walk_top(root, 0)

    def _extract_calls(self, fn_node, caller_id, edges, text):
        """Find call expressions within a function body."""
        stack = [fn_node]
        while stack:
            node = stack.pop()
            if node.type in ("call", "call_expression"):
                fn = node.child_by_field_name("function")
                callee = None
                if fn is not None:
                    if fn.type in ("identifier",):
                        callee = text(fn)
                    elif fn.type in ("attribute", "member_expression"):
                        # take the trailing property name
                        prop = fn.child_by_field_name("attribute") or fn.child_by_field_name("property")
                        if prop is not None:
                            callee = text(prop)
                if callee:
                    edges.append({"from": caller_id, "to": callee, "type": "call"})
            stack.extend(node.named_children)

    def _imports_from_node(self, node, text):
        mods = []
        t = text(node)
        # from X import Y  /  import a, b  /  import ... from 'x'
        m = re.search(r"from\s+([.\w]+)\s+import", t)
        if m:
            mods.append(m.group(1))
            return mods
        m = re.search(r"""from\s+['"]([^'"]+)['"]""", t)  # JS: import x from 'y'
        if m:
            mods.append(m.group(1))
            return mods
        m = re.search(r"""require\(['"]([^'"]+)['"]\)""", t)
        if m:
            mods.append(m.group(1))
            return mods
        m = re.match(r"\s*import\s+(.+)", t)
        if m:
            rest = m.group(1)
            for piece in rest.split(","):
                piece = piece.strip().split(" as ")[0].strip()
                if piece and re.match(r"^[.\w]+$", piece):
                    mods.append(piece)
        return mods

    def _parse_regex(self, rel, lang, src, nodes, edges):
        for nm in _finditer_names(REGEX_FUNC.get(lang), src):
            nodes.append({"id": f"{rel}::{nm}", "type": "function", "file": rel, "line": _line_of(src, nm)})
        for nm in _finditer_names(REGEX_CLASS.get(lang), src):
            nodes.append({"id": f"{rel}::{nm}", "type": "class", "file": rel, "line": _line_of(src, nm)})
        imp_re = REGEX_IMPORT.get(lang)
        if imp_re:
            for m in imp_re.finditer(src):
                grp = next((g for g in m.groups() if g), "")
                for mod in re.split(r"[\s,]+", grp.strip()):
                    mod = mod.strip().strip('"')
                    if mod:
                        to = self._resolve_import(mod) or mod
                        edges.append({"from": rel, "to": to, "type": "import"})

    def _resolve_import(self, module: str) -> str | None:
        """Best-effort: map a dotted/slashed module to a local file path."""
        mod = module.strip().lstrip(".")
        if not mod:
            return None
        candidates = []
        slashed = mod.replace(".", "/")
        for ext in (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".cs", ".java"):
            candidates.append(slashed + ext)
            candidates.append(slashed + "/__init__.py")
        for c in candidates:
            p = self.root / c
            if p.exists():
                return c.replace("\\", "/")
        return None

    # -- communities -------------------------------------------------------

    def _detect_communities(self, files: set[str], edges: list[dict]) -> list[dict]:
        adj: dict[str, set[str]] = defaultdict(set)
        for e in edges:
            a = e["from"].split("::", 1)[0]
            b = e["to"].split("::", 1)[0]
            if a in files and b in files and a != b:
                adj[a].add(b)
                adj[b].add(a)
        seen: set[str] = set()
        comps: list[list[str]] = []
        for f in sorted(files):
            if f in seen:
                continue
            comp = []
            dq = deque([f])
            seen.add(f)
            while dq:
                cur = dq.popleft()
                comp.append(cur)
                for nb in adj.get(cur, ()):
                    if nb not in seen:
                        seen.add(nb)
                        dq.append(nb)
            comps.append(sorted(comp))

        communities = []
        idx = 0
        for comp in comps:
            if len(comp) < 2:
                continue  # singletons aren't interesting communities
            idx += 1
            communities.append(
                {
                    "id": f"{_community_label(comp)}_cluster",
                    "members": comp,
                    "label": _community_label(comp).title(),
                }
            )
        return communities


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _finditer_names(regex, src):
    if not regex:
        return []
    return [m.group(1) for m in regex.finditer(src)]


def _line_of(src: str, name: str) -> int:
    idx = src.find(name)
    if idx < 0:
        return 1
    return src.count("\n", 0, idx) + 1


def _dedupe_edges(edges):
    seen = set()
    out = []
    for e in edges:
        key = (e["from"], e["to"], e["type"])
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def _community_label(members: list[str]) -> str:
    # most common directory segment, else common token from filenames
    from collections import Counter

    dirs = Counter()
    for m in members:
        parts = m.split("/")
        if len(parts) > 1:
            dirs[parts[-2]] += 1
    if dirs:
        return _slug(dirs.most_common(1)[0][0])
    stems = Counter()
    for m in members:
        stem = m.split("/")[-1].rsplit(".", 1)[0]
        stems[stem] += 1
    return _slug(stems.most_common(1)[0][0]) if stems else "module"


def _slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    return s or "module"
