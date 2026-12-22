"""Keep ordinary AGY tools independent from the unsupported managed write protocol."""
from pathlib import Path

from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import antigravity_dispatch as native, antigravity_progress as progress
from lib.hosts.antigravity_dispatch import _brain_roots, _FULL_LOG, _LOG
from lib.hosts.antigravity_dispatch import UNSUPPORTED
from lib.hosts.dispatch_contract import AGY_CONVERSATION_UUID, agy_handoff_placeholder


_READ_ONLY = {
    "read_file", "list_dir", "search_files", "grep_search", "find_by_name", "view_file",
    "update_steps", "update_focus", "ask_question",
}


def _native_directory(event: dict) -> Path | None:
    conversation = event.get("conversationId")
    if not isinstance(conversation, str) or not AGY_CONVERSATION_UUID.fullmatch(conversation):
        return None
    return next((brain / conversation for brain in _brain_roots()
                 if event.get("transcriptPath") in (str(brain / conversation / _LOG),
                                                    str(brain / conversation / _FULL_LOG))), None)


def _starts_managed(prompt: str) -> bool:
    return prompt.startswith(native._MARKER) and "\n" + native._REFERENCE_MARKER + "\n" in prompt


def handle(event: object, *, plugin: Path | None = None) -> dict:
    if not isinstance(event, dict) or event.get("hookEventName") != "PreToolUse":
        return {"decision": "allow"}
    tool = event.get("toolCall")
    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not isinstance(tool.get("args"), dict):
        return {"decision": "allow"}
    args = tool["args"]
    requests = args.get("Subagents")
    specs = [args, *(requests if isinstance(requests, list) else [])]
    if agy_handoff_placeholder(event) or any(
            isinstance(spec, dict) and isinstance(spec.get("Prompt"), str)
            and _starts_managed(spec["Prompt"]) for spec in specs):
        return {"decision": "deny", "reason": UNSUPPORTED}
    try:
        last_user = event.get("lastUserInput")
        if isinstance(last_user, str) and _starts_managed(last_user):
            raise TaskGraphError(UNSUPPORTED)
        directory = _native_directory(event)
        if directory is None:
            return {"decision": "allow"}
        startup = native.first_native_message(directory)
        if startup and _starts_managed(startup[1]):
            raise TaskGraphError(UNSUPPORTED)
        steps = progress._full_trace(directory / _FULL_LOG)
        if not steps and progress._proceed_content(last_user, directory / progress._PLAN_ARTIFACT):
            raise TaskGraphError(progress._PLAN_BLOCKED)
        if progress.current_native_plan(steps, directory) and tool["name"] not in _READ_ONLY:
            raise TaskGraphError(UNSUPPORTED)
        if tool["name"] == "manage_subagents" and args.get("Action") == "kill":
            for child in args.get("ConversationIds", []):
                if not isinstance(child, str) or not AGY_CONVERSATION_UUID.fullmatch(child):
                    raise TaskGraphError("Invalid native child identifier")
                prior = native.first_native_message(directory.parent / child)
                if prior and _starts_managed(prior[1]):
                    raise TaskGraphError(UNSUPPORTED)
    except (OSError, ValueError, RecursionError, TypeError) as exc:
        return {"decision": "deny", "reason": str(exc) if isinstance(exc, TaskGraphError) else UNSUPPORTED}
    return {"decision": "allow"}
