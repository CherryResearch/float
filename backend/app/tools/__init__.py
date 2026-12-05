"""Utility tool modules for the Float backend."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Dict

from . import actions as action_tools
from . import browser
from . import calendar as calendar_tools
from . import capability_docs, computer_tools, conversations, crawler
from . import graph as graph_tools
from . import local_files, memory, memory_history, reflections, routing, soul
from . import subchat as subchat_tools
from . import threads
from . import tool_help as help_tools

if TYPE_CHECKING:  # pragma: no cover - circular import safe guard
    from app.base_services import MemoryManager

BUILTIN_TOOLS: Dict[str, Callable[..., Any]] = {
    "crawl": crawler.crawl,
    "search_web": crawler.search_web,
    "open_url": browser.open_url,
    "computer.session.start": computer_tools.computer_session_start,
    "computer.session.stop": computer_tools.computer_session_stop,
    "computer.observe": computer_tools.computer_observe,
    "computer.act": computer_tools.computer_act,
    "computer.navigate": computer_tools.computer_navigate,
    "computer.windows.list": computer_tools.computer_windows_list,
    "computer.windows.focus": computer_tools.computer_windows_focus,
    "computer.app.launch": computer_tools.computer_app_launch,
    "camera.capture": computer_tools.camera_capture,
    "capture.list": computer_tools.capture_list,
    "capture.promote": computer_tools.capture_promote,
    "capture.delete": computer_tools.capture_delete,
    "shell.exec": computer_tools.shell_exec,
    "patch.apply": computer_tools.patch_apply,
    "mcp.call": computer_tools.mcp_call,
    "read_file": local_files.read_file,
    "list_dir": local_files.list_dir,
    "write_file": local_files.write_file,
    "create_event": calendar_tools.create_event,
    "create_task": calendar_tools.create_task,
    "list_tasks": calendar_tools.list_tasks,
    "generate_threads": threads.generate_threads_tool,
    "read_threads_summary": threads.read_threads_summary_tool,
    "compact_conversation_plan": conversations.compact_conversation_plan,
    "compact_conversation_preview": conversations.compact_conversation_preview,
    "compact_conversation_write": conversations.compact_conversation_write,
    "memory.save": memory.legacy_memory_save,
    "remember": memory.remember,
    soul.TOOL: soul.save_voice_note,
    "recall": memory.recall,
    "search_memory_history": memory_history.search_memory_history,
    "graph.update": graph_tools.update_graph,
    "graph.query": graph_tools.query_graph,
    "reflect": reflections.reflect,
    "list_reflections": reflections.list_reflections,
    "list_actions": action_tools.list_actions,
    "read_action_diff": action_tools.read_action_diff,
    "revert_actions": action_tools.revert_actions,
    "subchat": subchat_tools.subchat,
    "route_to_local_model": routing.route_to_local_model,
    "help": help_tools.help_tool,
    "tool_help": help_tools.tool_help,
    "tool_info": help_tools.tool_info,
    "read_capability_docs": capability_docs.read_capability_docs,
}


def register_builtin_tools(manager: "MemoryManager") -> None:
    """Register the built-in tool set with the provided memory manager."""
    for name, func in BUILTIN_TOOLS.items():
        manager.register_tool(name, func)


__all__ = [
    "crawler",
    "browser",
    "computer_tools",
    "calendar_tools",
    "local_files",
    "threads",
    "conversations",
    "memory",
    "graph_tools",
    "reflections",
    "action_tools",
    "subchat_tools",
    "routing",
    "help_tools",
    "BUILTIN_TOOLS",
    "register_builtin_tools",
]
