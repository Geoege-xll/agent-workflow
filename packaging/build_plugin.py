#!/usr/bin/env python3
"""离线装配三个官方宿主插件；唯一源保持原样，输出确定性的 ZIP。"""

from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import stat
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
# 构建入口先给出可行动的版本诊断，不能等tomllib等依赖抛出误导性导入异常。
if sys.version_info < (3, 11):
    raise SystemExit("Python >= 3.11 is required; use bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py")
sys.path.insert(0, str(ROOT))
from lib.skills.business_confirmation_policy import (
    ANTIGRAVITY_CONTEXT_SOURCE, ANTIGRAVITY_CONTEXT_TARGET,
    validate_business_confirmation_pack, validate_business_confirmation_texts,
)
from lib.skills.qa_review_policy import validate_pack_qa_review_policy
from lib.skills.role_skills import CORE_SKILLS, IMPLEMENTER_ROLES, ROLE_SKILLS, SELECTED_SKILLS
from lib.hosts.factory import ENTRY as HOST_ADAPTER_ENTRY, MANIFESTS

from lib.documents.prototype_review import LIVE_TOOL_ASSETS as PROTOTYPE_LIVE_TOOL_ASSETS
from lib.prototype.review_assembly import V4_TOOL_ASSETS as PROTOTYPE_V4_TOOL_ASSETS
from product.command_identity import load_identity
from product.release_channels import VERSION_SOURCE, version_from_bytes
from lib.skills.selected_skills import (
    DESKTOP_SKILL_ROOT, LOCK as SELECTED_LOCK, VENDOR as SELECTED_VENDOR,
    snapshot as selected_snapshot,
)


# 宿主原生角色的工具白名单随构建器一同校验摘要，避免交付已退役安装器的实现。
IMPLEMENTER_TOOLS = (
    "view_file",
    "list_dir",
    "find_by_name",
    "grep_search",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "run_command",
    "manage_task",
)
UIUX_TOOLS = (
    "view_file",
    "list_dir",
    "find_by_name",
    "grep_search",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "run_command",
    "manage_task",
    "search_web",
    "read_url_content",
    "generate_image",
)
QA_TOOLS = (
    "view_file",
    "list_dir",
    "find_by_name",
    "grep_search",
    "run_command",
    "manage_task",
    "search_web",
    "read_url_content",
)
ANTIGRAVITY_ROLE_TOOLS = {
    **{role: IMPLEMENTER_TOOLS for role in IMPLEMENTER_ROLES},
    "xy-uiux": UIUX_TOOLS,
    "xy-qa": QA_TOOLS,
}

HOSTS = ("codex", "claude", "antigravity")
IDENTITY = load_identity(ROOT)
PLUGIN_NAME = IDENTITY["plugin_name"]
CONFIG_SKILL = next(name for name, original in IDENTITY["skill_aliases"].items() if original == "agent-config")
PREFERENCE_SOURCE = "native_config/preference_contract.py"
PREFERENCE_PROJECTION = "plugins/dispatch_preferences.py"
# Codex 候选放在宿主不会自动发现的资源目录；显式准备组件消费此索引后，
# 才能创建用户或项目的原生定义。插件清单不因此增加未文档化的 agents 字段。
CODEX_NATIVE_CONTEXT = "plugins/codex/native-agent-context.md"
CLAUDE_PM_ORIGINAL = "plugins/claude/pm.md"
# 这些包内原文已有按路径验摘要的消费者。源码归入 platforms 后，仍保留原文键，
# 同时在 projections 指明实际仓库来源，让原生准备组件和已发布的资源查询可继续使用。
PACKAGED_HOST_ORIGINALS = {CODEX_NATIVE_CONTEXT, CLAUDE_PM_ORIGINAL, ANTIGRAVITY_CONTEXT_TARGET}
CODEX_NATIVE_INDEX = "native-agent-templates/codex/index.json"
CODEX_NATIVE_ROLE_PLACEHOLDER = "__XY_WORKFLOW_CODEX_ROLE__"
# 官方 CLI 1.5.5 的真实严格校验确认：技能正文最多加载 24,000 个 UTF-8
# 字节。构建阶段按同一正文边界拒绝超限，避免分发后才发现末尾流程被截断。
ANTIGRAVITY_SKILL_BODY_LIMIT = 24_000
# CLI 0.167.0 的真实插件读取仅在纯兼容清单形态发现 Hook；即使同时提供
# portable 根清单和兼容清单也会丢失 Hook。使用官方仍支持的单一兼容入口，
# 不同时写 root plugin.json，确保安装后的 review/trust 能列出当前定义。
# 原有 helper 的源包依赖显式列出。不给插件夹入中央管理器、TUI、旧安装器、
# Windows 启动器或原生配置业务本体；宿主 MCP 注册只调用经校验的独立组件。
# 产品合同只发布当前工作流和身份解析需要的文件。旧 checkout 即使遗留独立的
# product/VERSION，或向 product/ 放入其他未登记文件，也不能污染插件的版本权威。
PRODUCT_FILES = (
    "WORKFLOW.md", "GLOBAL_CONSTRAINTS.md", "AGENT_SCHEMA.md", "ROLES.yaml",
    "__init__.py", "command_identity.json", "command_identity.py", "release_channels.py",
)
LIB_FILES = (
    # 根层仅保留直接使用的公开 CLI 与解释器入口。各端装入同一组 C+ 归属模块。
    "__init__.py", "python_runtime.sh",
    "validate_project_docs.py",
    "runtime/__init__.py", "runtime/platform_fs.py", "runtime/safe_text.py",
    "runtime/plugin_resources.py", "runtime/task_sources.py",
    "runtime/contracts.py", "runtime/record_io.py", "runtime/scope_fields.py", "runtime/private_files.py",
    "maintenance/__init__.py", "maintenance/authorization.py", "maintenance/filesystem.py", "maintenance/workflow.py", "maintenance/project_cleanup.py",
    "harness/__init__.py", "harness/dispatch/__init__.py", "harness/dispatch/admission.py",
    "harness/dispatch/document_projection.py",
    "harness/dispatch/host_events.py", "harness/dispatch/native_evidence.py", "harness/dispatch/native_tools.py",
    "harness/dispatch/task_admission.py",
    "harness/dispatch/session_feedback.py", "harness/dispatch/session_inception.py", "harness/dispatch/session_flow.py",
    "harness/dispatch/session_auto_evidence.py",
    "harness/dispatch/session_pm.py", "harness/dispatch/session_authorization.py",
    "harness/dispatch/session_authorization_question.py", "harness/dispatch/shared_workspace.py",
    "harness/dispatch/session_skills.py", "harness/dispatch/session_roles.py", "harness/dispatch/session_native.py",
    "harness/dispatch/session_workspace.py", "harness/dispatch/write_guard.py",
    "harness/dispatch/session_confirmation.py", "harness/dispatch/session_protected.py", "harness/dispatch/session_integration.py",
    "harness/dispatch/private_storage.py", "harness/dispatch/session_storage.py", "harness/dispatch/plan_objects.py", "harness/dispatch/user_decisions.py",
    "harness/qa/__init__.py", "harness/qa/projection.py",
    "harness/qa/session_acceptance.py", "harness/qa/acceptance_retention.py", "harness/qa/session_delivery.py", "harness/qa/session_repositories.py",
    "harness/task_graph/__init__.py", "harness/task_graph/model.py", "harness/task_graph/fields.py",
    "harness/task_graph/standards.py", "harness/task_graph/records.py",
    "delivery/codex_rollout.py",
    "prototype/__init__.py", "prototype/delivery_contract.py", "prototype/feedback.py", "prototype/feedback_cli.py", "prototype/review_assembly.py",
)
HOST_LIB_FILES = ("__init__.py", "capabilities.py", "factory.py", "dispatch_contract.py", "native_processes.py", "host_events.py", "native_tools.py",
                  "native_questions.py", "pm_inputs.py", "native_generation.py", "document_receipts.py", "role_definitions.py", "handoff.py")
# 维护入口单独封闭白名单：既不遍历维护目录，也不读取独立产品源码或网页。
# 新的薄模块必须经显式审查后加入；Skill 不属于九个业务核心或角色预载列表。
MAINTENANCE_FILES = ("__init__.py", "launcher.sh", "launcher.py", "component_store.py", "component.json", "workflow_maintenance.py")
# 新交付服务与历史离线包分别消费各自冻结白名单；发行载荷取有序并集，不能用
# live 名单回验或扩写旧 V4 包。仍不遍历 templates 整树，未知文件不会借目录入包。
# file 入口四项由 live 权威名单提供；这里只按稳定顺序去重并集，避免装配层复制第二份名单。
PROTOTYPE_TOOL_ASSETS = tuple(dict.fromkeys((*PROTOTYPE_V4_TOOL_ASSETS, *PROTOTYPE_LIVE_TOOL_ASSETS)))
# 架构模板随插件分发，供 PM 在项目确有结构变化时选用。项目初始化只消费适配器模板，
# 不应因模板进入载荷就向空项目写入架构页或尚不可访问的目录链接。
TEMPLATE_FILES = ("project.yaml.example", "docs/STANDARDS.md", "docs/PLAN.md", "docs/PROJECT.md", "docs/ARCHITECTURE.md",
                  "prototype/page.html", "prototype/prototype.css",
                  *("prototype/" + name for name in PROTOTYPE_TOOL_ASSETS))
MAINTENANCE_SKILL = "plugins/maintenance/skills/" + CONFIG_SKILL + "/SKILL.md"
MAINTENANCE_CODEX_POLICY = "plugins/maintenance/skills/" + CONFIG_SKILL + "/agents/openai.yaml"
WORKFLOW_MAINTENANCE_SKILL = "plugins/maintenance/skills/xy-maintenance/SKILL.md"
MAINTENANCE_INVOCATIONS = {"codex": "$" + PLUGIN_NAME + ":" + CONFIG_SKILL,
                          "claude": "/" + PLUGIN_NAME + ":" + CONFIG_SKILL, "antigravity": "/" + CONFIG_SKILL}
# 固定发现位置和变换属于宿主合同。配置选择源文件，不能新增发现位置、执行
# 任意变换或覆盖已经装配好的共享资源。跨目录来源只允许明确登记的固定文件。
HOST_RESOURCE_TARGETS = {
    "codex": {CODEX_NATIVE_CONTEXT: "identity", "skills/" + CONFIG_SKILL + "/agents/openai.yaml": "identity",
              "hooks/hooks.json": "identity", "hooks/session_start.py": "identity",
              "hooks/result_closeout.py": "identity"},
    "claude": {"agents/pm.md": "main-session-entry", "settings.json": "identity",
               "hooks/hooks.json": "identity", "hooks/session_start.py": "identity"},
    "antigravity": {"rules/AGENTS.md": "main-session-rules",
                    "lib/hosts/antigravity_dispatch.py": "identity", "lib/hosts/antigravity_handoff.py": "identity",
                    "lib/hosts/antigravity_native_hook.py": "identity",
                    "lib/hosts/antigravity_progress.py": "identity", "hooks.json": "identity",
                    "hooks/native_dispatch.py": "identity", "hooks/native_progress.py": "identity"},
}
HOST_FIXED_RESOURCE_SOURCES = {
    "skills/" + CONFIG_SKILL + "/agents/openai.yaml": MAINTENANCE_CODEX_POLICY,
    "rules/AGENTS.md": "plugins/main-session-context.md",
    # 只有 AGY 配置可映射原生日志与项目内交接策略；其它端仅装配共同合同。
    "lib/hosts/antigravity_dispatch.py": "lib/hosts/antigravity_dispatch.py",
    "lib/hosts/antigravity_handoff.py": "lib/hosts/antigravity_handoff.py",
    "lib/hosts/antigravity_native_hook.py": "lib/hosts/antigravity_native_hook.py",
    "lib/hosts/antigravity_progress.py": "lib/hosts/antigravity_progress.py",
    "hooks.json": "platforms/antigravity/hooks.json",
    "hooks/native_dispatch.py": "platforms/antigravity/hooks/native_dispatch.py",
    "hooks/native_progress.py": "platforms/antigravity/hooks/native_progress.py",
}
MANIFEST_FIELDS = {
    "codex": {"name", "version", "description", "author", "skills", "hooks", "mcpServers"},
    "claude": {"name", "version", "description", "author"},
    "antigravity": {"$schema", "name", "displayName", "version", "description", "author"},
}
MODEL_SETTINGS_TARGETS = {"codex": ".mcp.json", "claude": ".mcp.json", "antigravity": "mcp_config.json"}
# Codex 兼容加载器以物理插件根解析相对 cwd，但不展开 stdio argv 中的插件变量。
MODEL_SETTINGS_ROOTS = {"codex": ".", "claude": "${CLAUDE_PLUGIN_ROOT}", "antigravity": "${PLUGIN_ROOT}"}


def json_bytes(value: object) -> bytes:
    """固定编码、键顺序与末尾换行，不把路径、时间或机器身份写入归档。"""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def validate_preference_reader(body: bytes) -> None:
    """独立投影的偏好只读合同仅依赖标准库，拒绝动态或相对导入。"""
    for node in ast.walk(ast.parse(body, filename=PREFERENCE_SOURCE)):
        if isinstance(node, ast.Call) and (isinstance(node.func, ast.Name) and node.func.id == "__import__" or isinstance(node.func, ast.Attribute) and node.func.attr == "import_module"):
            raise ValueError("dispatch preference reader must not use dynamic imports")
        if isinstance(node, ast.Import):
            modules = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise ValueError("dispatch preference reader must not use relative imports")
            modules = [node.module or ""]
        else:
            continue
        if any(module.split(".")[0] not in sys.stdlib_module_names for module in modules):
            raise ValueError("dispatch preference reader must use only the standard library")


def validate_manifest(host: str, manifest: dict, version: str) -> None:
    """对本产品实际使用的官方字段做封闭校验，不默默保留未文档化扩展。"""
    if not isinstance(manifest, dict) or set(manifest) != MANIFEST_FIELDS[host]:
        raise ValueError("manifest contains missing or undocumented product fields")
    if manifest["name"] != PLUGIN_NAME or manifest["version"] != version:
        raise ValueError("manifest identity/version must match this plugin build")
    if not isinstance(manifest["description"], str) or not manifest["description"].strip():
        raise ValueError("manifest description must be a nonempty string")
    if manifest["author"] != {"name": "Agent Workflow"}:
        raise ValueError("manifest author must match the product publisher")
    if host == "codex":
        if manifest["skills"] != "./skills/" or manifest["hooks"] != "./hooks/hooks.json":
            raise ValueError("Codex compatibility manifest must declare the packaged skills and hooks")
        if manifest["mcpServers"] != "./" + MODEL_SETTINGS_TARGETS[host]:
            raise ValueError("Codex compatibility manifest must declare the packaged model settings server")
    if host == "antigravity":
        if manifest["$schema"] != "https://antigravity.google/schemas/v1/plugin.json":
            raise ValueError("Antigravity manifest must declare its official schema")
        if manifest["displayName"] != "XY Workflow":
            raise ValueError("Antigravity display name must match the product")


def validate_model_settings(host: str, body: bytes) -> None:
    """固定入口和 argv 不允许安装、外部服务地址或任意参数进入自动启动。"""
    server = {"command": "bash", "args": [MODEL_SETTINGS_ROOTS[host] + "/plugins/maintenance/launcher.sh",
                                          "mcp", "--host", host]}
    if host == "codex":
        server["cwd"] = "."
    if json.loads(body) != {"mcpServers": {"model-settings": server}}:
        raise ValueError("model settings server must use the fixed local stdio launcher: " + host)


def read_source(source: Path, relative: str) -> bytes:
    """所有来源都是普通文件；即便链接目标在包内也拒绝，防止构建依赖隐式树。"""
    path = source / relative
    for node in (path, *path.parents):
        if node == source:
            break
        if node.is_symlink():
            raise ValueError("source must not use symlinks: " + relative)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("source must be a regular file: " + relative)
    return path.read_bytes()


def _read_host_source(source: Path, relative: str) -> bytes:
    # 先拒绝配置或映射源的硬链接，避免固定相对路径能间接引用构建树外的字节。
    # 共用读取器继续检查祖先链接与普通文件类型，也保留现有构建调用方的签名。
    if (source / relative).lstat().st_nlink != 1:
        raise ValueError("host resource must be a single-link source: " + relative)
    return read_source(source, relative)


def load_host_profile(source: Path, host: str) -> tuple[dict, dict[str, str]]:
    """读取宿主装配规则，验证路径及变换合同并返回本次读取的来源摘要。"""
    relative = f"platforms/{host}/host_profile.json"
    body = _read_host_source(source, relative)

    def unique_fields(items: list[tuple[str, object]]) -> dict:
        fields = {}
        for key, value in items:
            if key in fields:
                raise ValueError("host profile contains a duplicate field: " + key)
            fields[key] = value
        return fields

    profile = json.loads(body, object_pairs_hook=unique_fields)
    if not isinstance(profile, dict) or set(profile) != {
        "schema_version", "host", "manifest_target", "resource_context_source", "role_projection", "resources",
    }:
        raise ValueError("host profile contains missing or unknown fields: " + relative)
    if type(profile["schema_version"]) is not int or profile["schema_version"] != 1 or profile["host"] != host:
        raise ValueError("host profile identity or schema does not match the build host: " + relative)
    if profile["manifest_target"] != MANIFESTS[host]:
        raise ValueError("host profile must use its official manifest target: " + relative)
    expected_context = ANTIGRAVITY_CONTEXT_SOURCE if host == "antigravity" else "plugins/plugin-context.md"
    if profile["resource_context_source"] != expected_context:
        raise ValueError("host profile must use its resource context: " + relative)
    expected_roles = "codex-native-templates" if host == "codex" else "native-agents"
    if profile["role_projection"] != expected_roles:
        raise ValueError("unsupported host role projection: " + relative)
    if not isinstance(profile["resources"], list):
        raise ValueError("host profile resources must be an array: " + relative)
    targets = HOST_RESOURCE_TARGETS[host]
    seen = set()
    for entry in profile["resources"]:
        if not isinstance(entry, dict) or set(entry) not in ({"source", "target"}, {"source", "target", "transform"}):
            raise ValueError("host resource contains missing or unknown fields: " + relative)
        source_name, target = entry["source"], entry["target"]
        if not isinstance(target, str) or target not in targets:
            raise ValueError("host resource target is outside its allowed layout: " + relative)
        if target in seen:
            raise ValueError("host resource target is duplicated: " + target)
        if entry.get("transform", "identity") != targets[target]:
            raise ValueError("host resource transform is not allowed for: " + target)
        if not isinstance(source_name, str) or any(part in {"", ".", ".."} for part in source_name.split("/")) \
                or any(char in source_name for char in ("\\", "\x00", ":")):
            raise ValueError("host resource source must be a canonical relative path: " + relative)
        fixed_source = HOST_FIXED_RESOURCE_SOURCES.get(target)
        if (fixed_source and source_name != fixed_source) or (
            not fixed_source and not source_name.startswith(f"platforms/{host}/")
        ):
            raise ValueError("host resource source is outside its allowed root: " + source_name)
        seen.add(target)
    if seen != targets.keys():
        raise ValueError("host profile is missing required resources: " + relative)
    return profile, {relative: digest(body)}


def tree_files(source: Path, relative: str) -> list[str]:
    """目录遍历只用于声明过的载荷根；缓存、编译产物从不进入候选。"""
    root = source / relative
    if root.is_symlink() or not root.is_dir():
        raise ValueError("source tree must be a physical directory: " + relative)
    files = []
    for node in sorted(root.rglob("*")):
        name = node.relative_to(source).as_posix()
        if node.is_symlink():
            raise ValueError("source must not use symlinks: " + name)
        if "__pycache__" in node.parts or node.suffix in {".pyc", ".pyo"}:
            continue
        if node.is_file():
            files.append(name)
    return files


def split_frontmatter(body: bytes) -> tuple[bytes, bytes]:
    """只切开已有 YAML 边界，不解析或重写唯一源的正文。"""
    match = re.match(rb"\A---\r?\n.*?\r?\n---\r?\n", body, re.S)
    if match is None:
        raise ValueError("skill/role must have complete frontmatter")
    return body[:match.end()], body[match.end():]


def with_preamble(body: bytes, preamble: bytes) -> bytes:
    """保留原始前置元数据和正文的字节，仅在二者之间加入指定入口说明。"""
    header, original_body = split_frontmatter(body)
    return header + b"\n" + preamble + b"\n" + original_body


def render_skill(body: bytes, adapter_source: str, *, conversation_entry: bool = False) -> bytes:
    """独立发现的核心 Skill 也能从自身位置找到同包适配，不依赖主会话初始化。

    此处只写相对链接。由实际加载 Skill 的实例判断当前来源和内容是否完整，
    不跨实例共享已读状态，也不把开发机的绝对路径固化到可搬移的插件包中。
    """
    locator = (
        "Resolve the plugin root two directories above this Skill's physical directory. "
        f"Use the [host resource instructions](../../{adapter_source}) from this package. "
        "This instance may reuse the complete instructions from the same physical source and version. "
        "Read them on an independent start or when missing. Reread them if the source or version changes.\n"
    )
    if conversation_entry:
        # 三端发现入口共用这个前缀。先区分无需读盘的对话，再说明资源解析的先后：
        # 如果把宿主说明和业务引用列为同批读取，来源尚未获准就会触发多个额外弹窗。
        # 只有缺失说明时才串行等它返回；同源同版本已完整载入时仍直接复用。
        locator = ("For discussion, clarification, or a summary, answer directly when the conversation "
                   "already provides enough information. Skip project, adapter, and plugin reads. "
                   "If delegated work needs resources and this instance lacks the host instructions, "
                   "first read only the linked host resource instructions. Wait for that read to succeed "
                   "before selecting material for the current stage. Keep the full product workflow, "
                   "stage references, and project files out of that first read. If access is denied, "
                   "stop dependent work and respect the denial across tools.\n" + locator)
    return with_preamble(body, locator.encode("utf-8"))


def render_maintenance_route(body: bytes, host: str) -> bytes:
    """主会话和维护 Skill 使用同一宿主调用名及允许动作；重绑仅在 Codex 入口可选。"""
    actions = b"open|browser|status|doctor|rebind" if host == "codex" else b"open|browser|status|doctor"
    return (body.replace(b"@HOST@", host.encode("ascii"))
            .replace(b"@INVOCATION@", MAINTENANCE_INVOCATIONS[host].encode("ascii"))
            .replace(b"@MAINTENANCE_ACTIONS@", actions))


def render_main_context(body: bytes, host: str, envelope_source: str) -> bytes:
    """主会话适配仅提供分支，不将业务适配注入维护 Skill 或 Worker。

    host 和调用名称来自构建枚举而非用户输入；项目路径留给真实 session/workspace，
    不在构建时写入开发机 cwd、源码路径或默认项目。业务适配在业务分支中延迟读取。
    """
    if host == "antigravity":
        # AGY 始终加载 rules/AGENTS.md。明确只有配置维护依赖显式调用，
        # 否则宿主容易把通用开头理解成业务开发必须先由用户手动调用 Skill。
        body = body.replace(b"**Delegated work.**", (
            "An ordinary request for development, a design deliverable, or independent QA enters "
            "xy-workflow. Prior explicit authorization still applies to the same scope. Independent QA "
            "requires an actual reviewer. Use the discussion and explicit maintenance routes when applicable.\n"
            "Managed dispatch requires a supported C+ host. Do not grant write access here.\n\n"
            "**Delegated work.**"
        ).encode("utf-8"))
    return render_maintenance_route(body, host).replace(b"@BUSINESS_ADAPTER@", envelope_source.encode("ascii"))


def render_maintenance_skill(body: bytes, host: str) -> bytes:
    """只应用宿主支持的显式调用元数据，正文不叠加 workflow envelope。"""
    header, original_body = split_frontmatter(body)
    if host in {"claude", "antigravity"}:
        # 两宿主官方插件 Skill 均支持此 frontmatter；不添加 fork 或宽泛工具批准。
        header = header.removesuffix(b"---\n") + b"disable-model-invocation: true\n---\n"
    return render_maintenance_route(header + original_body, host)


def validate_maintenance_descriptor(source: Path, version: str) -> None:
    """复用薄组件的只读描述符校验；插件构建始终不导入 native_config。

    仅加载已经过 read_source 普通文件/软链检查的固定白名单模块。该模块只依赖
    标准库；descriptor 不创建目录、不下载、不安装，因此独立业务源码缺席仍可构建。
    """
    spec = importlib.util.spec_from_file_location("awf_build_component_store", source / "plugins/maintenance/component_store.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        component = module.descriptor(source / "plugins/maintenance/component.json")
        if component["version"] != version:
            raise ValueError("组件描述与 product/PLUGIN_VERSION 不一致，请按当前源码重建组件及其描述")
    except module.ComponentError as error:
        raise ValueError("maintenance component descriptor is invalid: " + str(error)) from None


def validate_antigravity_skill_body(relative: str, body: bytes) -> None:
    """按原生加载口径去掉 frontmatter 与边界空白，校验实际 UTF-8 字节预算。"""
    _, loaded_body = split_frontmatter(body)
    size = len(loaded_body.strip())
    if size > ANTIGRAVITY_SKILL_BODY_LIMIT:
        raise ValueError(f"Antigravity skill body exceeds {ANTIGRAVITY_SKILL_BODY_LIMIT} bytes: "
                         f"{relative} ({size} bytes); the native host would truncate it")


CLAUDE_WORKER_START = (
    b"Use the current PM handoff for this assignment and the permissions Claude provides. "
    b"Stay within the assigned workspace, role and scope. Do not delegate. "
    b"Return actual findings, command evidence and gaps through the host's reporting channel. "
    b"Use SubagentHandback when required by Claude. Only independent QA issues a review verdict. "
    b"The PM records results and decides acceptance.\n\n"
)


def render_agent(role: str, body: bytes, envelope: bytes, host: str) -> bytes:
    """宿主仅转换 frontmatter；完整角色正文与统一资源适配原样组合，不另写流程。"""
    header, original_body = split_frontmatter(body)
    match = re.search(rb"(?m)^description: (.+)$", header)
    if match is None:
        raise ValueError("role is missing canonical description: " + role)
    description = match.group(1).decode("utf-8").strip()
    lines = ["---", "name: " + role, "description: " + json.dumps(description)]
    if host == "claude":
        envelope = CLAUDE_WORKER_START + envelope
        # Enforce non-delegation for all subagents and read-only file tools for
        # xy-qa via official Claude plugin subagent disallowedTools frontmatter.
        disallowed = ["Agent", "Write", "Edit", "NotebookEdit"] if role == "xy-qa" else ["Agent"]
        lines.append("disallowedTools:")
        lines.extend("  - " + tool for tool in disallowed)
        # 使用官方插件命名空间引用既有技能；不内联第二份方法论。
        lines.append("skills:")
        lines.extend("  - " + PLUGIN_NAME + ":" + skill for skill in ROLE_SKILLS[role])
    else:
        lines.extend(("model: inherit", "mainAgent: false", "subagent: true", "inheritMcp: true",
                      "inheritCustomizations: true"))
        # 沿用原AGY适配器的角色工具合同，避免继承全工具后意外获得嵌套派发，
        # 也不能把QA必要的只读命令验证能力从静态资源中裁掉。
        lines.append("tools:")
        lines.extend("  - " + tool for tool in ANTIGRAVITY_ROLE_TOOLS[role])
        lines.append("skills:")
        lines.extend("  - skills/" + skill for skill in ROLE_SKILLS[role])
    return ("\n".join(lines) + "\n---\n\n").encode("utf-8") + envelope + b"\n" + original_body


def render_codex_native_template(role: str, body: bytes, context: bytes) -> tuple[str, bytes]:
    """Project the named role with C+ readiness and isolation instructions."""
    header, _ = split_frontmatter(body)
    match = re.search(rb"(?m)^description: (.+)$", header)
    if match is None:
        raise ValueError("role is missing canonical description: " + role)
    description = match.group(1).decode("utf-8").strip()
    instructions = context.decode("utf-8").replace(CODEX_NATIVE_ROLE_PLACEHOLDER, role)
    fields = {"name": role, "description": description, "developer_instructions": instructions}
    return description, ("\n".join(key + " = " + json.dumps(value, ensure_ascii=False)
                                   for key, value in fields.items()) + "\n").encode("utf-8")


# 只识别引言中的四处发行声明。正文中的历史记录保留原文。
GUIDE_TITLE = r"^# xy-workflow (\S+)\r?$"
DOC_VERSION_FIELDS = {
    "README.md": (r"^本源码为 \*\*xy-workflow ([^*\s]+)\*\*",),
    "plugins/INSTALL.md": (r"^本页对应 `xy-workflow ([^`\s]+)`",),
    "plugins/PLUGIN.md": (GUIDE_TITLE, r"^本包为 `xy-workflow ([^`\s]+)`"),
}


def read_plugin_version(source: Path) -> tuple[str, bytes]:
    body = read_source(source, VERSION_SOURCE)
    return version_from_bytes(body), body


def version_documents(source: Path, version: str, *, sync: bool = False) -> dict[str, bytes]:
    """打包只读取已核对的字节；显式同步时先校验全部声明，再逐文件原子替换。"""
    documents = {}
    changes = {}
    stale = []
    for relative, fields in DOC_VERSION_FIELDS.items():
        original = read_source(source, relative)
        try:
            contents = original.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError(f"{relative}：无法读取当前版本声明，字节偏移 {error.start} 处不是有效 UTF-8") from error
        intro, separator, rest = contents.partition("\n## ")
        for field in fields:
            matches = list(re.finditer(field, intro, flags=re.MULTILINE))
            if len(matches) != 1:
                raise ValueError(f"{relative}：期望一处 {version} 的当前版本声明，实际找到 {len(matches)} 处（{field}）")
            match = matches[0]
            if field == GUIDE_TITLE and match.start() != 0:
                raise ValueError(f"{relative}:1：首行应为 # xy-workflow {version}")
            actual = match[1]
            if actual != version:
                line = intro.count("\n", 0, match.start(1)) + 1
                stale.append(f"{relative}:{line}：实际 {actual}，期望 {version}")
                intro = intro[:match.start(1)] + version + intro[match.end(1):]
        documents[relative] = (intro + separator + rest).encode("utf-8")
        if documents[relative] != original:
            changes[relative] = original

    if stale and not sync:
        raise ValueError("文档与 product/PLUGIN_VERSION 不一致，请运行 --sync-version-docs：\n" + "\n".join(stale))
    with ExitStack() as stack:
        staged = {}
        for relative in changes:
            path = source / relative
            staging = stack.enter_context(tempfile.TemporaryDirectory(dir=path.parent))
            temporary = Path(staging) / path.name
            temporary.write_bytes(documents[relative])
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            staged[relative] = temporary
        for relative, original in changes.items():
            if read_source(source, relative) != original:
                raise ValueError(f"{relative}：同步过程中原文已变更，请重新运行")
        for relative, temporary in staged.items():
            temporary.replace(source / relative)
    return documents


def payload(source: Path, host: str) -> dict[str, bytes]:
    if host not in HOSTS:
        raise ValueError("unsupported plugin host")
    source = source.resolve(strict=True)
    version, version_body = read_plugin_version(source)
    errors = validate_business_confirmation_pack(source, host)
    errors.extend(validate_pack_qa_review_policy(source, host))
    if errors:
        raise ValueError("source workflow contract failed: " + "; ".join(errors))
    documents = version_documents(source, version)
    result = {VERSION_SOURCE: version_body}
    profile, source_files = load_host_profile(source, host)
    source_files[VERSION_SOURCE] = digest(version_body)
    for name in ("plugins/INSTALL.md", "plugins/PLUGIN.md"):
        source_files[name] = digest(documents[name])
    source_files["packaging/build_plugin.py"] = digest(read_source(source, "packaging/build_plugin.py"))
    projections = {}

    def copy(relative: str, target: str | None = None, *, single_link: bool = False) -> None:
        reader = _read_host_source if single_link else read_source
        body = reader(source, relative)
        result[target or relative] = body
        source_files[relative] = digest(body)
        if target and target != relative:
            projections[target] = {"source": relative, "transform": "identity"}
            if target in PACKAGED_HOST_ORIGINALS:
                source_files[target] = source_files[relative]

    # documents 提供原型评审及共享文档读写依赖，反馈实现由 LIB_FILES 明确装配。
    for name in PRODUCT_FILES:
        copy("product/" + name)
    # 宿主目录同时维护打包配置和运行时文档，仅 references 和既有两份宿主说明原样分发。
    for folder in ("roles", "platforms/shared", f"platforms/{host}/references",
                   "lib/documents", "lib/delivery", "lib/project", "lib/skills"):
        for relative in tree_files(source, folder):
            copy(relative)
    if host == "codex":
        copy("platforms/codex/WORKER_CONSTRAINTS.md")
    elif host == "claude":
        copy("platforms/claude/hooks/README.md")
    for relative in TEMPLATE_FILES:
        copy("templates/" + relative)
    for name in LIB_FILES:
        copy("lib/" + name)
    for name in HOST_LIB_FILES:
        copy("lib/hosts/" + name)
    for name in ("plugins/__init__.py", "plugins/source_pack.py", "plugins/project_context.py", "plugins/plugin-context.md"):
        copy(name, single_link=name == "plugins/plugin-context.md")
    # 三宿主的 helper 和 Playwright 都依赖这里的受管会话检查。仅 Codex 和 Claude 提供派发入口。
    copy("lib/harness/dispatch/harness_cli.py", single_link=True)
    if host in ("codex", "claude"):
        copy("plugins/runtime_store.py", single_link=True)
        copy("plugins/task_view.py", single_link=True)
        copy("plugins/xy-harness", single_link=True)
    # 第三方依赖在非发现vendor区原样装配；统一锁先拒绝缺失/额外/篡改/链接。
    # 构建消费同一批已验证字节，不执行上游脚本、不联网，也不套内部Skill envelope。
    selected_lock, selected_files = selected_snapshot(source)
    copy(SELECTED_LOCK)
    for relative, body in selected_files.items():
        result[relative] = body
        source_files[relative] = digest(body)
    # 桌面 Skill 由宿主直接发现官方原版。各端共用同一份已校验的原文、相对引用及
    # LICENSE，不注入工作流 envelope。程序仍位于按架构区分的 vendor 目录，CLI
    # 可以按上游约定在自身旁边找到同版本 helper。
    desktop_vendor = SELECTED_VENDOR + "/agent-desktop/"
    desktop_body = selected_files[desktop_vendor + DESKTOP_SKILL_ROOT + "/SKILL.md"]
    header, _ = split_frontmatter(desktop_body)
    if not re.search(rb"(?m)^name: agent-desktop$", header) or re.search(rb"(?m)^(hooks|allowed-tools)[ \t]*:", header):
        raise ValueError("official agent-desktop must retain its name without permission/hook metadata")
    for relative, body in selected_files.items():
        if relative.startswith(desktop_vendor + DESKTOP_SKILL_ROOT + "/"):
            target = relative.removeprefix(desktop_vendor)
        elif relative == desktop_vendor + "LICENSE":
            target = DESKTOP_SKILL_ROOT + "/LICENSE"
        else:
            continue
        result[target] = body
        projections[target] = {"source": relative, "transform": "identity"}
    if host == "antigravity":
        validate_antigravity_skill_body(DESKTOP_SKILL_ROOT + "/SKILL.md", desktop_body)
    # 其余精选上游技能仍由现有 xy 别名薄适配公开；原名、正文和元数据保留在 vendor。
    adapters = tree_files(source, "plugins/selected-skills")
    if {path.split("/")[2] for path in adapters} != SELECTED_SKILLS:
        raise ValueError("selected adapters must match the workflow skill registry")
    for adapter in adapters:
        copy(adapter)
        target = adapter.replace("plugins/selected-skills/", "skills/", 1)
        result[target] = result[adapter]
        projections[target] = {"source": adapter, "transform": "identity"}
        if target.endswith("/SKILL.md"):
            header, _ = split_frontmatter(result[adapter])
            name = target.split("/")[1]
            if not re.search(rb"(?m)^name: " + name.encode("ascii") + rb"$", header) or re.search(rb"(?m)^(hooks|allowed-tools):", header):
                raise ValueError("selected adapter must use its public name without permission/hook metadata")
        if host == "antigravity" and target.endswith("/SKILL.md"):
            validate_antigravity_skill_body(target, result[target])
    # 唯一允许进入工作流插件的独立配置来源：只读合同按字节原样投影，包内不建
    # native_config 目录，也不复制业务服务。双摘要显式说明来源与投影的同源关系。
    preference_reader = read_source(source, PREFERENCE_SOURCE)
    validate_preference_reader(preference_reader)
    result[PREFERENCE_PROJECTION] = preference_reader
    source_files[PREFERENCE_SOURCE] = digest(preference_reader)
    projections[PREFERENCE_PROJECTION] = {
        "source": PREFERENCE_SOURCE, "transform": "identity",
        "source_sha256": digest(preference_reader),
        "projection_sha256": digest(result[PREFERENCE_PROJECTION]),
    }
    result["INSTALL.md"] = documents["plugins/INSTALL.md"]
    guide = documents["plugins/PLUGIN.md"]
    for target in ("PLUGIN.md", "README.md"):
        result[target] = guide
        projections[target] = {
            "source": "plugins/PLUGIN.md", "transform": "plugin-guide-version-v1",
            "source_sha256": source_files["plugins/PLUGIN.md"], "projection_sha256": digest(guide),
            "dependencies": {VERSION_SOURCE: source_files[VERSION_SOURCE]},
        }
    # 完整适配仍随包交付给独立实例，原生角色也保留其权限边界。核心 Skill
    # 只引用本宿主的适配文件；通过来源记录可核对链接实际指向的包内字节。
    envelope_path = ANTIGRAVITY_CONTEXT_TARGET if host == "antigravity" else profile["resource_context_source"]
    if envelope_path not in result:
        copy(profile["resource_context_source"], envelope_path, single_link=True)
    envelope = result[envelope_path]
    copy("plugins/main-session-context.md", single_link=True)
    main_context = render_main_context(result["plugins/main-session-context.md"], host, envelope_path)
    # 规范源保留原样用于摘要；只对主会话实际加载的投影应用固定宿主适配。
    result["main-session-context.md"] = main_context
    projections["main-session-context.md"] = {"source": "plugins/main-session-context.md",
                                               "transform": host + "-main-session-route-v1"}
    for resource in profile["resources"]:
        relative, target = resource["source"], resource["target"]
        transform = resource.get("transform", "identity")
        if target in result:
            raise ValueError("host resource must not replace a shared payload file: " + target)
        if transform == "main-session-entry":
            copy(relative, CLAUDE_PM_ORIGINAL, single_link=True)
            result[target] = with_preamble(result[CLAUDE_PM_ORIGINAL], main_context)
            projections[target] = {"source": relative, "transform": "main-session-entry-route-v1",
                                   "adapter": "plugins/main-session-context.md"}
        elif transform == "main-session-rules":
            # AGY 的主会话规则放在官方 rules 目录；源上下文已经在上面装配和校验。
            result[target] = main_context
            projections[target] = {"source": relative, "transform": "antigravity-main-session-route-v1"}
        else:
            # 原生声明只在包里投影为资源；客户端继续管理发现、Hook 信任与运行。
            copy(relative, target, single_link=True)
    for name in MAINTENANCE_FILES:
        copy("plugins/maintenance/" + name)
    validate_maintenance_descriptor(source, version)
    settings_target = MODEL_SETTINGS_TARGETS[host]
    copy(f"platforms/{host}/model-settings.mcp.json", settings_target)
    validate_model_settings(host, result[settings_target])
    copy(MAINTENANCE_SKILL)
    target = "skills/" + CONFIG_SKILL + "/SKILL.md"
    result[target] = render_maintenance_skill(result[MAINTENANCE_SKILL], host)
    projections[target] = {"source": MAINTENANCE_SKILL,
                           "transform": host + "-maintenance-explicit-v1"}
    if host == "antigravity":
        validate_antigravity_skill_body(target, result[target])
    else:
        copy(WORKFLOW_MAINTENANCE_SKILL)
        target = "skills/xy-maintenance/SKILL.md"
        result[target] = render_maintenance_skill(result[WORKFLOW_MAINTENANCE_SKILL], host)
        projections[target] = {"source": WORKFLOW_MAINTENANCE_SKILL,
                               "transform": host + "-maintenance-explicit-v1"}
    skills = sorted(CORE_SKILLS)
    for relative in sorted(result.copy()):
        if not relative.startswith("platforms/shared/skills/"):
            continue
        target = relative.removeprefix("platforms/shared/")
        if relative.endswith("/SKILL.md"):
            result[target] = render_skill(result[relative], envelope_path,
                                          conversation_entry=relative == "platforms/shared/skills/xy-workflow/SKILL.md")
            if host == "antigravity":
                validate_antigravity_skill_body(target, result[target])
            transform = "skill-plugin-locator-v1"
        else:
            result[target] = result[relative]
            transform = "identity"
        projections[target] = {"source": relative, "transform": transform}
        if transform != "identity":
            projections[target]["adapter"] = envelope_path
    if profile["role_projection"] == "native-agents":
        for role in sorted(ROLE_SKILLS):
            relative, target = "roles/" + role + ".md", "agents/" + role + ".md"
            result[target] = render_agent(role, result[relative], envelope, host)
            projections[target] = {"source": relative, "transform": host + "-agent-frontmatter-envelope-v1",
                                   "adapter": envelope_path}
    else:
        entries = []
        dependencies = {name: digest(result[name]) for name in
                        ("product/ROLES.yaml", "platforms/codex/WORKER_CONSTRAINTS.md", CODEX_NATIVE_CONTEXT)}
        context_text = result[CODEX_NATIVE_CONTEXT].decode("utf-8")
        for placeholder, relative in (("__XY_RUNTIME_SHA256__", "lib/python_runtime.sh"),
                                      ("__XY_ENTRY_SHA256__", "plugins/source_pack.py")):
            if context_text.count(placeholder) != 1 or relative not in source_files:
                raise ValueError("incompatible Codex bootstrap entry: " + relative)
            context_text = context_text.replace(placeholder, source_files[relative])
        context = context_text.encode("utf-8")
        for role in sorted(ROLE_SKILLS):
            relative = "roles/" + role + ".md"
            target = "native-agent-templates/codex/" + role + ".toml"
            description, result[target] = render_codex_native_template(
                role, result[relative], context)
            entries.append({"name": role, "description": description,
                            "path": target, "sha256": digest(result[target])})
            projections[target] = {"source": relative, "transform": "codex-managed-role-bootstrap-v1",
                                   "adapter": CODEX_NATIVE_CONTEXT, "dependencies": dependencies,
                                   "source_sha256": digest(result[relative]),
                                   "projection_sha256": digest(result[target])}
        result[CODEX_NATIVE_INDEX] = json_bytes({"schema_version": 1, "product": PLUGIN_NAME,
                                                "host": "codex", "version": version, "templates": entries})
        projections[CODEX_NATIVE_INDEX] = {
            "source": "product/ROLES.yaml", "transform": "codex-native-template-index-v1",
            "source_sha256": digest(result["product/ROLES.yaml"]),
            "projection_sha256": digest(result[CODEX_NATIVE_INDEX]),
            "dependencies": {item["path"]: item["sha256"] for item in entries}}
    template = f"platforms/{host}/plugin.json.in"
    template_body = _read_host_source(source, template)
    manifest = json.loads(template_body.decode("utf-8").replace("@PLUGIN_VERSION@", version).replace("@PLUGIN_NAME@", PLUGIN_NAME))
    validate_manifest(host, manifest, version)
    source_files[template] = digest(template_body)
    result[profile["manifest_target"]] = json_bytes(manifest)
    # 安装后无需原始构建配置。唯一组装入口参与 payload 摘要，运行时与现有
    # 官方清单及物理包根一起校验，业务命令参数无法改变此宿主选择。
    result[HOST_ADAPTER_ENTRY] = json_bytes(
        {"schema_version": 1, "host": host, "manifest_target": profile["manifest_target"]})
    # workflow-sources只列原样存在于包内的规范路径。模板和重命名手册留在外层
    # provenance，避免resolver把源仓专用路径误当作可读取的安装资源。
    files = {relative: expected for relative, expected in source_files.items()
             if relative in result and digest(result[relative]) == expected}
    result["workflow-sources.json"] = json_bytes({"schema_version": 1, "files": files})
    loaded_errors = validate_business_confirmation_texts(
        [(Path("product/WORKFLOW.md"), result["product/WORKFLOW.md"].decode("utf-8")),
         *( (Path("skills") / skill / "SKILL.md", result["skills/" + skill + "/SKILL.md"].decode("utf-8"))
            for skill in skills )])
    if loaded_errors:
        raise ValueError("loaded workflow contract failed: " + "; ".join(loaded_errors))
    result["sources.json"] = json_bytes({
        "schema_version": 1, "plugin_version": version, "plugin_name": PLUGIN_NAME, "host": host,
        "product": "workflow-core",
        "hook_trust_required": host == "codex",
        "source_files": source_files, "projections": projections,
        # 仓库首页只参与版本校验；包内同名 README.md 是插件手册的投影。
        "validation_sources": {"README.md": digest(documents["README.md"])},
        "payload_sha256": {name: digest(body) for name, body in result.items()},
        "validation": {"business_confirmation_policy": "passed", "execution_contract": "passed",
                       "single_qa_policy": "passed", "loaded_confirmation_policy": "passed",
                       "selected_skills_integrity": "passed"},
        "selected_dependencies": {name: {"repository": item["repository"], "commit": item["commit"],
                                         "lock": SELECTED_LOCK, "canonical_root": SELECTED_VENDOR + "/" + name}
                                  for name, item in selected_lock["dependencies"].items()},
        "runtime_verified": False,
        "pending_acceptance": ["native dispatch and independent context", "native model and effort application",
                               "in-flight task resource retention across host plugin updates"],
    })
    return result


def archive_modes(files: dict[str, bytes]) -> dict[str, int]:
    """唯一归档模式权威：返回含普通文件类型位的100644或100755。

    官方包的可执行资源从同一锁读取，锁所在前缀同时用于local-source投影；
    自有入口只匹配主包根和两种官方安装源前缀，避免按文件名后缀误授执行位。
    producer与publisher必须共用本函数，不能各自猜测扩展名或复制可执行白名单。
    """
    locked_modes = {}
    for name, body in files.items():
        if name == SELECTED_LOCK or name.endswith("/" + SELECTED_LOCK):
            prefix = name.removesuffix(SELECTED_LOCK)
            for dependency, item in json.loads(body)["dependencies"].items():
                for relative, record in item["files"].items():
                    mode = record.get("mode", 0o644)
                    # 即使调用者尚未完成完整锁校验，也不能让归档或发行比较放宽权限。
                    if type(mode) is not int or mode not in {0o644, 0o755}:
                        raise ValueError("archive file mode must be 644 or 755")
                    locked_modes[prefix + SELECTED_VENDOR + "/" + dependency + "/" + relative] = mode
    executable = {"plugins/source_pack.py", "lib/python_runtime.sh", "plugins/maintenance/launcher.sh",
                  "plugins/xy-harness"}
    roots = ("", f"plugins/{PLUGIN_NAME}/", f"{PLUGIN_NAME}/")
    entries = {root + entry for root in roots for entry in executable}
    return {name: stat.S_IFREG | locked_modes.get(name, 0o755 if name in entries else 0o644)
            for name in files}


def write_archive(files: dict[str, bytes], target: Path) -> None:
    """插件ZIP和市场源ZIP共用固定顺序、时间、权限与压缩参数。"""
    modes = archive_modes(files)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative, body in sorted(files.items()):
            entry = zipfile.ZipInfo(relative, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = modes[relative] << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, body, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    target.with_suffix(".zip.sha256").write_text(digest(target.read_bytes()) + "  " + target.name + "\n", encoding="ascii")


def build(source: Path, output: Path, host: str) -> Path:
    """内容变化才改变摘要；独立配置产品仅共享经闭包检查的唯一只读合同。"""
    files = payload(source, host)
    version = json.loads(files["sources.json"])["plugin_version"]
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"{IDENTITY['artifact_prefix']}-{host}-{version}.zip"
    write_archive(files, target)
    return target


def unpack_archive(archive: Path, destination: Path) -> None:
    """将构建产物展开到调用方准备的目录，保留 ZIP 的 Unix 文件模式。"""
    # ZipFile.extractall 只写正文，不能保留上游 CLI/helper 的执行位。本地源和
    # 包外消费测试共用这一条解包路径，避免测试夹具把完整发行误装成不可执行版本。
    with zipfile.ZipFile(archive) as package:
        for entry in package.infolist():
            relative = Path(entry.filename)
            if relative.is_absolute() or ".." in relative.parts or stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError("local source ZIP must contain only in-root regular resources")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(package.read(entry))
            target.chmod((entry.external_attr >> 16) & 0o777)


def local_source(archive: Path, output: Path, host: str) -> Path:
    """把已经构建的精确ZIP展开为官方本地source，不指向源码仓或未发布远端。

    只创建全新的载荷目录；重复目标明确拒绝，避免覆盖用户已经检查或修改的安装源。
    市场索引与插件实体同根分发，每个相对source都能离线解析到实际文件。
    """
    market = output / "local" / host
    market.mkdir(parents=True, exist_ok=False)
    plugin = market / (PLUGIN_NAME if host == "antigravity" else "plugins/" + PLUGIN_NAME)
    plugin.mkdir(parents=True)
    unpack_archive(archive, plugin)
    if host == "codex":
        manifest = {"name": IDENTITY["marketplaces"]["local"], "plugins": [{
            "name": PLUGIN_NAME, "source": {"source": "local", "path": "./plugins/" + PLUGIN_NAME},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity",
        }]}
        target = market / ".agents/plugins/marketplace.json"
    elif host == "claude":
        manifest = {"name": IDENTITY["marketplaces"]["local"], "owner": {"name": "Agent Workflow"},
                    "plugins": [{"name": PLUGIN_NAME, "source": "./plugins/" + PLUGIN_NAME}]}
        target = market / ".claude-plugin/marketplace.json"
    else:
        write_archive({path.relative_to(market).as_posix(): path.read_bytes()
                       for path in sorted(market.rglob("*")) if path.is_file()},
                      archive.with_name(archive.stem + "-local-source.zip"))
        return plugin
    target.parent.mkdir(parents=True)
    target.write_bytes(json_bytes(manifest))
    write_archive({path.relative_to(market).as_posix(): path.read_bytes()
                   for path in sorted(market.rglob("*")) if path.is_file()},
                  archive.with_name(archive.stem + "-local-source.zip"))
    return market


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--host", choices=(*HOSTS, "all"), default="all")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output-dir", type=Path)
    action.add_argument("--sync-version-docs", action="store_true",
                        help="从 product/PLUGIN_VERSION 同步三份源码文档的当前版本声明")
    parser.add_argument("--local-source", action="store_true", help="同时输出完整官方本地市场/目录载荷；输出目录须为新候选")
    args = parser.parse_args()
    try:
        if args.sync_version_docs:
            if args.local_source or args.host != "all":
                parser.error("--sync-version-docs 不能与宿主打包选项组合")
            source = args.source.resolve(strict=True)
            version, _ = read_plugin_version(source)
            version_documents(source, version, sync=True)
            print(f"文档当前版本已同步为 {version}")
            return 0
        if args.local_source:
            # 创建前一次性检查所有目标，避免重复候选目录导致新ZIP与旧市场源混杂。
            for host in HOSTS if args.host == "all" else (args.host,):
                existing = args.output_dir / "local" / host
                if existing.exists() or existing.is_symlink():
                    raise ValueError("local source output already exists; use a new candidate directory")
        for host in HOSTS if args.host == "all" else (args.host,):
            archive = build(args.source, args.output_dir, host)
            print(archive)
            if args.local_source:
                print(local_source(archive, args.output_dir, host))
                print(archive.with_name(archive.stem + "-local-source.zip"))
    except (ValueError, OSError) as exc:
        print("[ERROR] " + str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
