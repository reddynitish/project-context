"""Keyword-based query engine over graph.json. No LLM required."""

from __future__ import annotations

import re

_STOPWORDS = {
    "what", "who", "whom", "which", "does", "do", "is", "are", "the", "a", "an",
    "in", "of", "for", "to", "me", "show", "list", "all", "calls", "call",
    "called", "import", "imports", "imported", "function", "functions", "class",
    "classes", "largest", "biggest", "community", "communities", "file", "files",
    "and", "that", "this", "from", "by", "about", "give", "tell",
}


def extract_identifier(question: str) -> str:
    """Pull the most likely target name out of a natural-language question.

    Priority: last quoted string, then word after of/in/for/to, then last
    capitalized / dotted / snake-ish token, then last non-stopword token.
    """
    q = question.strip()

    # 1. quoted string
    m = re.findall(r"""['"`]([^'"`]+)['"`]""", q)
    if m:
        return m[-1].strip()

    tokens = re.findall(r"[A-Za-z_][\w./]*", q)
    if not tokens:
        return ""

    # 2. word following a preposition
    low = [t.lower() for t in tokens]
    for prep in ("of", "in", "for", "to", "calls", "call", "imports", "import"):
        if prep in low:
            i = len(low) - 1 - low[::-1].index(prep)  # last occurrence
            if i + 1 < len(tokens):
                cand = tokens[i + 1]
                if cand.lower() not in _STOPWORDS:
                    return cand

    # 3. last token that looks like an identifier (dotted, snake, or Capitalized)
    for t in reversed(tokens):
        if t.lower() in _STOPWORDS:
            continue
        if "." in t or "_" in t or "/" in t or (t[0].isupper()) or t.islower():
            return t

    # 4. last non-stopword
    for t in reversed(tokens):
        if t.lower() not in _STOPWORDS:
            return t
    return tokens[-1]


def query(graph: dict, question: str) -> str:
    if not graph or not graph.get("nodes"):
        return "Graph is empty. Run scan_project first."

    q = question.lower()
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])

    # communities
    if "communit" in q or "cluster" in q:
        comms = graph.get("communities", [])
        if not comms:
            return "No communities detected in the graph."
        return "\n".join(f"- {c['label']}: {c['members']}" for c in comms)

    # largest / biggest files (by node count attributed to each file)
    if "largest" in q or "biggest" in q:
        from collections import Counter

        counts = Counter()
        for n in nodes:
            if n.get("type") in ("function", "class"):
                counts[n.get("file", "")] += 1
        if not counts:
            files = [n["id"] for n in nodes if n.get("type") == "file"]
            return f"Files in graph: {files}"
        ranked = counts.most_common(10)
        return "Largest files (by defined functions/classes):\n" + "\n".join(
            f"- {f}: {c} defs" for f, c in ranked if f
        )

    # what calls X / who calls X
    if "call" in q:
        target = extract_identifier(q)
        callers = [
            e["from"]
            for e in edges
            if e.get("type") == "call" and (target in e["to"] or e["to"].endswith("::" + target))
        ]
        callers = sorted(set(callers))
        return (
            f"Callers of '{target}': {callers}"
            if callers
            else f"Nothing calls '{target}' in the graph."
        )

    # what does X import
    if "import" in q:
        source = extract_identifier(q)
        imports = sorted(
            {e["to"] for e in edges if e.get("type") == "import" and source in e["from"]}
        )
        return (
            f"'{source}' imports: {imports}"
            if imports
            else f"'{source}' has no recorded imports."
        )

    # what functions / classes are in X
    if "function" in q or "method" in q:
        f = extract_identifier(q)
        fns = [n["id"] for n in nodes if n.get("type") == "function" and f in n.get("file", "")]
        return f"Functions in '{f}': {fns}" if fns else f"No functions found in '{f}'."

    if "class" in q:
        f = extract_identifier(q)
        cls = [n["id"] for n in nodes if n.get("type") == "class" and f in n.get("file", "")]
        return f"Classes in '{f}': {cls}" if cls else f"No classes found in '{f}'."

    return (
        "Could not parse question. Try: 'what calls X', 'what does X import', "
        "'what functions are in X', 'what classes are in X', 'show communities', "
        "'largest files'."
    )
