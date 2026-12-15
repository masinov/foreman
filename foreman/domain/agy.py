"""What a role on agy (the Antigravity CLI) may ask for (docs/adr/new-agy-backend.md).

Roles name tools with Claude Code's names. agy's own permission rules know
four kinds of them, so a role on agy names only these. The runner turns them
into agy's rules (``runner.agy.run_settings``); role loading refuses what agy
cannot keep (``definitions.roles``).
"""

from __future__ import annotations

COMMAND_TOOL_NAMES: tuple[str, ...] = ("Bash",)
READ_TOOL_NAMES: tuple[str, ...] = ("Read", "Grep", "Glob")
EDIT_TOOL_NAMES: tuple[str, ...] = ("Write", "Edit", "MultiEdit", "NotebookEdit")
FETCH_TOOL_NAMES: tuple[str, ...] = ("WebFetch",)
#: agy's web search runs whatever its rules say: a role cannot be kept from it.
SEARCH_TOOL_NAME = "WebSearch"

#: agy's own tools that only read the working copy, and the one that runs commands.
#: A step's ``tool_name`` is sometimes the tool's own name (``view_file``) and
#: sometimes its kind (``read_file``, seen with agy 1.5.27); both are listed.
AGY_READ_TOOLS: frozenset[str] = frozenset(
    {"read_file", "view_file", "grep_search", "find_by_name", "list_dir"}
)
AGY_COMMAND_TOOL = "run_command"

#: Every tool name a role on agy may list.
AGY_TOOLS: tuple[str, ...] = (
    *COMMAND_TOOL_NAMES,
    *READ_TOOL_NAMES,
    *EDIT_TOOL_NAMES,
    *FETCH_TOOL_NAMES,
    SEARCH_TOOL_NAME,
)

#: Why agy cannot run a sandboxed step.
NO_SANDBOX_REASON = (
    "agy cannot keep a step to Foreman's sandbox: its web search reaches the network "
    "whatever Foreman allows, and the working copy's own agy hooks (.agents/hooks.json) "
    "would run with the step"
)
#: Why agy cannot run a step with no tools.
NO_TOOLS_REASON = "agy cannot run a step with no tools: its web search cannot be turned off"
#: Why agy cannot keep a role from searching the web.
NO_SEARCH_LIMIT_REASON = "agy cannot keep a step from searching the web"
