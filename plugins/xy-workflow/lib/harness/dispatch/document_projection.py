"""Full 文档评估只确定范围与字节变化，受审内容及验收证据仍由 QA 核验。"""
from pathlib import Path

from lib.documents.validate_project_docs import project_docs_layout
from lib.harness.qa.projection import capture_documents, projection_kind
from lib.harness.task_graph.fields import SHA256_RE, safe_relative_path, string_list
from lib.harness.task_graph.model import TaskGraphError


_FIELDS = {"project_docs_update", "change_type", "affected_features", "project_index_update", "reason"}
_CHANGES = ("added", "updated", "replaced", "reimplemented", "removed", "restored", "split", "merged",
            "renamed", "cancelled", "none")


def validate(value: dict) -> dict:
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise TaskGraphError("controlled_document_projection requires exactly the five decision fields")
    for field in ("project_docs_update", "project_index_update"):
        if value[field] not in ("required", "not_required"):
            raise TaskGraphError(f"{field} must be required or not_required")
    if not isinstance(value["reason"], str) or not value["reason"].strip():
        raise TaskGraphError("controlled_document_projection requires a non-empty reason")
    features = string_list(value["affected_features"], "affected_features")
    if bool(features) != (value["project_docs_update"] == "required"):
        raise TaskGraphError("affected_features must list paths exactly when project_docs_update is required")
    changed = bool(features) or value["project_index_update"] == "required"
    if value["change_type"] not in _CHANGES or (value["change_type"] == "none") == changed:
        raise TaskGraphError("change_type must be none only for a decision without updates")
    if len(set(features)) != len(features):
        raise TaskGraphError("affected_features requires distinct document paths")
    for name in features:
        if (safe_relative_path(name, "affected_features") != name or Path(name).suffix != ".md"
                or not name.isprintable() or any(part.startswith(".") for part in Path(name).parts)):
            raise TaskGraphError("affected_features requires non-hidden Markdown paths")
    return {**value, "affected_features": list(features)}


def _scope(root, adapter, value):
    decision = validate(value)
    if decision["change_type"] == "none":
        return {}, set()
    if adapter not in ("project.yaml", ".awf/project.yaml"):
        raise TaskGraphError("controlled_document_projection requires the selected project adapter")
    try:
        _, docs = project_docs_layout(root, Path(adapter))
    except (OSError, ValueError) as exc:
        raise TaskGraphError(f"invalid document projection layout: {exc}") from exc
    index = docs["project"]
    architecture = Path(index).with_name("ARCHITECTURE.md").as_posix()
    names = set(decision["affected_features"])
    for name in names:
        if (name.casefold() in (index.casefold(), docs["standards"].casefold())
                or name != architecture and projection_kind(name, docs) != "plan"):
            raise TaskGraphError("affected_features must refer to configured topics or ARCHITECTURE.md")
    if decision["project_index_update"] == "required":
        names.add(index)
    return docs, names


def paths(root: Path, adapter: str, value: dict) -> set[str]:
    return _scope(root, adapter, value)[1]


def capture(root: Path, adapter: str, value: dict) -> dict:
    docs, names = _scope(root, adapter, value)
    try:
        return capture_documents(root, docs, sorted(names)) if names else {}
    except OSError as exc:
        raise TaskGraphError(f"cannot read projected document: {exc}") from exc


def verify(root: Path, adapter: str, value: dict, before: dict, after: dict | None = None) -> dict:
    """始终按原决定取实物，不把外部摘要中的键当作文件路径。"""
    current = capture(root, adapter, value)
    if (not isinstance(before, dict) or before.keys() != current.keys()
            or any(not isinstance(s, str) or not SHA256_RE.fullmatch(s) for s in before.values())):
        raise TaskGraphError("document projection baseline requires exact paths and SHA256")
    for name, digest in current.items():
        if before[name] == digest:
            raise TaskGraphError(f"required document not updated: {name}")
    if after is not None and current != after:
        raise TaskGraphError("document projection no longer matches the recorded update")
    return current


FIELD = "controlled_document_projection"


def assess(task, fields):
    """新 Full 合同及范围修订必须由 PM 明示决定，不能从文件扩展名推断。"""
    if task.get("task_type") == "writer" and task.get("workflow_level", "Full") == "Full":
        validate(fields.get(FIELD))


def required_paths(root, payload, qa):
    if qa.get("qa_batch", {}).get("kind") == "batch" or qa.get("qa_batch_parent") or qa.get("workflow_level") != "Full":
        return set()
    names = set()
    for writer in payload["tasks"]:
        if (writer["request_id"] == qa["request_id"] and writer["task_type"] == "writer"
                and FIELD in writer):
            adapter = writer.get("controlled_document_access", {}).get("adapter")
            names.update(paths(root, adapter, writer[FIELD]))
    return names


def pending(root, payload, qa):
    selected = set(qa.get("qa_projection_baselines", {})) | required_paths(root, payload, qa)
    return selected - {entry["path"] for entry in qa.get("qa_projection", {}).get("documents", [])}
