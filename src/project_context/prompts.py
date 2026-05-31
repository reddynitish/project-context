"""MCP prompt templates injected into AI client context on demand."""

SESSION_START_TEMPLATE = """You are starting a new coding session on the project at: {path}

STEP 1 — Load context
Call get_context("{path}") now. Read everything it returns carefully.

STEP 2 — Load structure
Call scan_project("{path}") to refresh the knowledge graph if the project has changed since last session. Then call diff_graph("{path}") to see what changed.

STEP 3 — Confirm understanding
Before doing any work, confirm you have read and understood:
- The project overview and architecture from context.md
- The active todos
- The last 3 session summaries
- Any recent architectural decisions

STEP 4 — State your plan
Tell the user what you understand about the project and what you plan to work on this session.

Only after completing steps 1-4 should you begin working on the user's request.
"""

SESSION_END_TEMPLATE = """You are closing your coding session on: {path}

Complete ALL of the following steps before ending the session:

STEP 1 — Update context
Call write_context("{path}", content, "{model}") where content is an updated context.md that reflects what you learned about the project this session. Include any new patterns you discovered, gotchas you hit, or architectural understanding you gained. Write it as if briefing a senior engineer who has never seen this project.

STEP 2 — Log decisions
For each meaningful architectural or design decision you made this session, call log_decision("{path}", ..., "{model}"). Do not log trivial decisions. Do log: library choices, data structure choices, API design decisions, things you tried and rejected.

STEP 3 — Update todos
Call update_todos("{path}", add=[...new items...], done=[...completed items...], "{model}"). Add any new tasks you discovered. Mark tasks you completed. Be specific — the next AI needs to know exactly what was done and what is left.

STEP 4 — Log session
Call log_session("{path}", "{model}", files_touched=[...], summary="..."). The summary should be 2-3 sentences: what was accomplished, what was left incomplete, and the most important thing the next session should know.

STEP 5 — Confirm
Tell the user: "Session context saved. The next AI session on this project will start with full context."
"""
