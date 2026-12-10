"""网页及脚本共用的原生 Agent 文件服务；无工作流角色或中央安装依赖。"""

from __future__ import annotations

from dataclasses import dataclass, replace
import copy
import hashlib
import os
from pathlib import Path
import re
import secrets
import threading
import time

from . import activation, activation_codecs, adapters, codecs, inventory, preferences, preparation, storage
from .contracts import (ConfigError, ConflictError, FIELDS, HOSTS, MAX_BATCH,
                        MAX_INVENTORY_BYTES, absolute_path, host_name, json_bytes,
                        unique_json, validate_fields)
from .models import catalog as model_catalog
from .version_probe import observe_claude_version


@dataclass(frozen=True)
class _Context:
    host: str
    scope: str
    project: Path | None
    inventory: inventory.Inventory
    activation: activation.Activation
    revision: str
    preferences: preferences.Preferences
    preparation: preparation.Source | None = None
    project_identity: tuple = ()


@dataclass(frozen=True)
class _Plan:
    before: _Context
    writes: tuple[storage.Write, ...]
    created: float
    kind: str = "native"
    catalog_stamp: str | None = None
    registered_local: preparation.RegisteredLocalRebind | None = None

    @property
    def cost(self):
        # 准备来源随计划持有全部候选正文，容量记账也须覆盖未选择的候选，
        # 避免选择单个 ID 却在大量未确认计划中隐式保留整组模板。
        candidate_bytes = sum(len(item.body) for item in self.before.preparation.candidates) if self.before.preparation else 0
        return self.before.inventory.total_bytes + self.before.activation.total_bytes + len(self.before.preferences.snapshot.body or b"") + candidate_bytes + sum(len(item.after) for item in self.writes)


class ModelService:
    def __init__(self, data_dir: Path, home: Path | None = None, *, client_versions: dict | None = None, preparation_source=None):
        self.data_dir = absolute_path(data_dir)
        self.home = absolute_path(home if home is not None else Path.home())
        # 恢复入口必须保留“显式隔离 home”与“宿主环境选根”的区别。
        # 仅保存最终 home 路径会丢失这一来源，重开时无条件传 --home 将使
        # CODEX_HOME / CLAUDE_CONFIG_DIR 原有覆盖语义失效。
        self._explicit_home = home is not None
        # 来源只接受启动器显式交付的物理插件根。初始化摘要绑定服务复用身份；
        # 每次 context/preview/apply 仍重新读取来源，不能把旧候选缓存当成新证据。
        self.preparation_source = absolute_path(preparation_source) if preparation_source is not None else None
        prepared = preparation.capture(self.preparation_source)
        self.preparation_identity = [str(self.preparation_source) if self.preparation_source else None,
                                     prepared.revision if prepared else None]
        self.environment = dict(os.environ)
        self.environment["HOME"] = str(self.home)
        # 显式 home 是测试/脚本隔离边界；父进程的真实宿主定位不能覆盖它。
        # 配置服务与脱离服务的插件 reader 共用唯一路径规则；data_dir 只定位服务。
        self.host_roots = {host: preferences.contract.host_root(host, home, self.environment) for host in HOSTS}
        self.environment.update(CODEX_HOME=str(self.host_roots["codex"]),
                                CLAUDE_CONFIG_DIR=str(self.host_roots["claude"]))
        if client_versions is not None and (not isinstance(client_versions, dict) or set(client_versions) - set(HOSTS)):
            raise ConfigError("可信宿主版本无效")
        self._versions = dict(client_versions or {})
        if any(not isinstance(value, str) or not re.fullmatch(r"\d{1,6}\.\d{1,6}\.\d{1,6}", value) for value in self._versions.values()):
            raise ConfigError("可信宿主版本须是稳定版本号")
        self._version_status, self._catalogs, self._plans = {}, {}, {}
        self._lock = threading.RLock()

    def _capture(self, host, scope="global", project=None, *, allow_malformed_preferences=False):
        host_name(host)
        if not isinstance(scope, str) or scope not in {"global", "project"}:
            raise ConfigError("配置范围无效")
        if (scope == "project") != (project is not None):
            raise ConfigError("项目范围必须指定绝对项目路径，通用范围不指定项目")
        path = absolute_path(project) if project is not None else None
        identity = storage.project_identity(path) if path is not None else ()
        found = inventory.discover(host, self.home, path, host_roots=self.host_roots)
        enabled = activation.capture(host, scope, path, self.host_roots[host], data_dir=self.data_dir,
                                     home=self.home if self._explicit_home else None,
                                     environment=self.environment, preparation_source=self.preparation_source)
        preferred = preferences.capture(host, self.host_roots[host], path, allow_malformed=allow_malformed_preferences)
        revision = hashlib.sha256(json_bytes([host, scope, str(path) if path else None, identity, found.revision(), enabled.revision(), preferred.revision()])).hexdigest()
        prepared = preparation.capture(self.preparation_source) if host == "codex" else None
        return _Context(host, scope, path, found, enabled, revision, preferred, prepared, identity)

    def _capabilities(self, state):
        host = state.host
        result = adapters.capabilities(host, self._versions.get(host), self._version_status.get(host, "not_probed"))
        if state.preferences.document is None:
            result["native_file_writes"] = False
        return result

    @staticmethod
    def _writable(agent, scope):
        if agent.origin == "plugin":
            return False, "Plugin assets are read-only; no official per-agent override is assumed."
        if (scope == "global" and agent.origin != "user") or (scope == "project" and agent.origin != "project"):
            return False, "Select the definition's own scope before editing its native file."
        if not agent.snapshot.identity[2] & 0o200:
            return False, "The native definition has no owner write permission."
        return True, None

    def _row(self, agent, scope, *, complete=True):
        fields = dict(agent.document.fields)
        view = adapters.invocation(agent.host, agent.invoke_name, fields, version=self._versions.get(agent.host),
                                   definition_status=agent.definition_status,
                                   resolution_complete=complete and agent.invoke_name_verified)
        writable, reason = self._writable(agent, scope)
        return {"role": agent.id, "name": agent.document.name, "native_name": agent.document.name,
                "invoke_name": agent.invoke_name, "origin": agent.origin, "scope": agent.scope,
                "invoke_name_verified": agent.invoke_name_verified, "inventory_complete": complete,
                "source_path": str(agent.path), "source_identity": agent.source_id, "plugin": agent.plugin,
                "description": "".join(char for char in agent.document.description if char.isprintable())[:512],
                "writable": writable, "read_only_reason": reason, "enabled": agent.enabled,
                "definition_status": agent.definition_status, "shadowed": agent.definition_status == "shadowed",
                "shadowed_by": agent.shadowed_by, "effective_definition": agent.definition_status == "effective_in_discovered_sources",
                "overrides": fields, "effective": {field: fields.get(field, "inherit") for field in FIELDS},
                "effective_scope": "native_definition_preferences",
                "sources": {field: agent.origin if field in fields else "host_unresolved" for field in FIELDS},
                "dispatch_ready": view["dispatch_ready"], "invoke_ready": view["invoke_ready"],
                "blocked_reason": view["blocked_reason"], "per_invocation": view["per_invocation"],
                "runtime_verified": False}

    @staticmethod
    def _read_only_definition(row, issue):
        # 偏好不可解析时保留原生定义的字段与来源；不提供可消费的派发参数或写入能力。
        reason = issue["message"]
        return {**row, "writable": False, "read_only_reason": row["read_only_reason"] or reason,
                "dispatch_ready": False, "invoke_ready": False, "blocked_reason": reason,
                "per_invocation": {"parameters": {}, "ready": False, "blocked_reason": reason}}

    def _public(self, state):
        # 目录缓存来源与配置写入 CAS 是两个独立概念。这里只检查同源摘要，
        # 不启动宿主、不续期缓存；来源变化由界面比对 catalog.source_stamp 后
        # 标记目录过期，不能因此清空已有草稿或改变 context.revision。
        diagnostics = list(state.inventory.diagnostics)
        if state.host == "codex" and self.preparation_source is not None and state.preparation is None:
            diagnostics.append(preparation.unavailable_diagnostic(self.preparation_source))
        try:
            catalog_stamp = model_catalog.source_stamp(self.host_roots[state.host], state.project,
                                                        self.environment, host=state.host)
        except (ValueError, OSError, TypeError, RecursionError):
            catalog_stamp = None
            message = "模型目录来源暂时无法安全读取；现有目录不能视为最新，请修复来源后刷新。"
            if state.preferences.document is not None:
                message += "调用偏好仍可编辑。"
            diagnostics.append({"code": "catalog_source_unavailable",
                                "message": message,
                                "runtime_verified": False})
        result = {"host": state.host, "scope": state.scope, "project": str(state.project) if state.project else None,
                  "revision": state.revision, "catalog_source_stamp": catalog_stamp,
                  "roles": [self._row(agent, state.scope, complete=state.inventory.complete) for agent in state.inventory.agents],
                  "capabilities": self._capabilities(state), "diagnostics": diagnostics,
                  "workflow_activation": state.activation.public,
                  "runtime_verified": False, "inventory_complete": state.inventory.complete,
                  "discovery_scope": "documented_local_files_and_observed_install_records"}
        if state.preferences.document is not None:
            result["dispatch_preferences"] = preferences.public(state.preferences, state.scope, state.inventory.agents)
        else:
            issue = preferences.diagnostic(state.preferences.path)
            diagnostics.append(issue)
            result["roles"] = [self._read_only_definition(row, issue) for row in result["roles"]]
            # 继续展示实际启停观察值，禁用保存；原有启停诊断与来源不参与偏好降级。
            enabled = state.activation.public
            result["workflow_activation"] = {**enabled, "writable": False,
                                             "read_only_reason": enabled["read_only_reason"] or issue["message"]}
        return result

    def context(self, host, scope="global", project=None):
        return self._public(self._capture(host, scope, project, allow_malformed_preferences=True))

    def _selection(self, state, values):
        cached = self._catalogs.get((state.host, str(state.project)))
        if cached is None or state.host != "codex":
            return "Model and effort capability are unverified; saving a definition does not verify execution."
        try:
            fresh = model_catalog.source_stamp(self.host_roots[state.host], state.project, self.environment, host=state.host)
        except (ValueError, OSError):
            return "Model capability source is unavailable; capability remains unverified."
        if cached.get("source_stamp") != fresh:
            raise ConflictError("模型能力来源已变化，请刷新目录后重新预览")
        selected = next((row for row in cached["models"] if row["id"] == values.get("model")), None)
        if selected is not None and selected.get("efforts_verified") and "effort" in values:
            if values["effort"] not in selected["efforts"]:
                raise ConfigError("实际模型目录不支持所选推理档位；请清除 effort 或使用目录档位")
            return "Reasoning capability metadata was observed; actual model execution remains unverified."
        return "Model capability remains unverified for this definition."

    def preview(self, request):
        request = unique_json(json_bytes(request))
        if (not isinstance(request, dict) or "host" not in request
                or set(request) - {"host", "scope", "project", "revision", "edits", "reset", "workflow_activation", "dispatch_preferences"}):
            raise ConfigError("预览请求字段无效")
        if "dispatch_preferences" in request and ({"edits", "reset", "workflow_activation"} & set(request)):
            raise ConfigError("调用偏好必须独占预览，不与原生定义或启停混合")
        if "workflow_activation" in request and ({"edits", "reset"} & set(request)):
            raise ConfigError("工作流启停不能与模型编辑或重置混合预览")
        state = self._capture(request["host"], request.get("scope", "global"), request.get("project"))
        if not isinstance(request.get("revision"), str) or request["revision"] != state.revision:
            raise ConflictError("原生 Agent 清单或文件在编辑后变化")
        if "dispatch_preferences" in request:
            writes, changes, warnings = preferences.preview(state.preferences, state.scope, request["dispatch_preferences"],
                                                            state.inventory.agents, lambda values: self._selection(state, values))
            return self._store_preview(state, writes, changes, warnings, kind="dispatch_preferences")
        if "workflow_activation" in request:
            writes, changes, warnings = activation.preview(state.activation, request["workflow_activation"])
            return self._store_preview(state, writes, changes, warnings, kind="workflow_activation")
        edits, reset = request.get("edits", {}), request.get("reset", False)
        if not isinstance(edits, dict) or type(reset) is not bool or (reset and edits):
            raise ConfigError("编辑与重置参数无效")
        agents = {agent.id: agent for agent in state.inventory.agents}
        warnings = ["Native files are saved directly; current-session loading and actual execution are unverified."]
        if reset:
            edits = {agent.id: {field: None for field in agent.document.fields}
                     for agent in state.inventory.agents if self._writable(agent, state.scope)[0] and agent.document.fields}
            warnings.append("Reset clears model/effort only in writable definitions of the selected scope; plugin assets and agent bodies are preserved.")
        if len(edits) > MAX_BATCH:
            raise ConfigError("一次最多编辑 64 个原生 Agent")
        changes, writes = [], []
        for opaque, fields in edits.items():
            if opaque not in agents:
                raise ConfigError("Agent ID 不属于当前发现清单")
            agent = agents[opaque]
            writable, reason = self._writable(agent, state.scope)
            if not writable:
                raise ConfigError("Agent 为只读来源，请选择可写原生定义")
            if not isinstance(fields, dict) or not fields:
                raise ConfigError("每个 Agent 须给出部分模型字段")
            checked = validate_fields(state.host, fields, edits=True)
            after = codecs.patch(state.host, agent.snapshot.body, checked)
            after_fields = codecs.parse(state.host, after).fields
            warnings.append(self._selection(state, after_fields))
            if after == agent.snapshot.body:
                continue
            writes.append(storage.Write(opaque, agent.path, agent.snapshot, after))
            for field in FIELDS:
                before, new = agent.document.fields.get(field), after_fields.get(field)
                if before != new:
                    changes.append({"role": opaque, "name": agent.document.name, "origin": agent.origin,
                                    "field": field, "before": before, "after": new,
                                    "effective_before": before or "inherit", "effective_after": new or "inherit",
                                    "source_before": agent.origin if before is not None else "host_unresolved",
                                    "source_after": agent.origin if new is not None else "host_unresolved"})
        if sum(len(item.after) for item in writes) > 8 * 1024 * 1024:
            raise ConfigError("一次批量原生文件超过容量限制")
        return self._store_preview(state, writes, changes, warnings)

    def _store_preview(self, state, writes, changes, warnings, *, kind="native"):
        """启停和模型共用容量、TTL、单次消费与保存计划，不创建第二事务通道。"""
        cached = self._catalogs.get((state.host, str(state.project)))
        stamp = None
        if kind != "workflow_activation" and cached and cached.get("status") == "ready":
            try:
                fresh = model_catalog.source_stamp(self.host_roots[state.host], state.project,
                                                   self.environment, host=state.host)
            except (ValueError, OSError, TypeError, RecursionError):
                # _selection 已把不可得来源明确降为未知；手输偏好未采用目录
                # 能力，不能在保存阶段又偷偷绑定此前缓存而使其必然失败。
                fresh = None
            if fresh is None:
                warnings.append("模型目录来源无法安全读取，本次偏好按未知能力保存；旧目录能力不作为当前证据。")
            elif fresh != cached.get("source_stamp"):
                # _selection 与计划存储之间也可能换源；可读的新来源绝不能
                # 被当成未知手输而绕过此前目录选择的并发保护。
                raise ConflictError("模型目录来源在预览期间变化，请刷新后重新预览")
            else:
                stamp = fresh
        plan = _Plan(state, tuple(writes), time.monotonic(), kind, stamp)
        with self._lock:
            self._plans = {key: value for key, value in self._plans.items() if plan.created - value.created < 900}
            if len(self._plans) >= 128 or sum(item.cost for item in self._plans.values()) + plan.cost > 32 * 1024 * 1024:
                raise ConfigError("服务端预览容量已满，请稍后重新预览")
            opaque = secrets.token_urlsafe(32)
            self._plans[opaque] = plan
        agents = {agent.id: agent for agent in state.inventory.agents}
        selected = [self._row(agents[item.role], state.scope, complete=state.inventory.complete) for item in writes if item.role in agents]
        blocked = [row["blocked_reason"] for row in selected if row["blocked_reason"]]
        deferred = kind == "dispatch_preferences"
        blocked_reason = ("调用偏好等待当前宿主工具能力映射；保存不证明运行生效。" if kind == "dispatch_preferences" else
                          "; ".join(dict.fromkeys(blocked)) or None)
        return {"preview_id": opaque, "kind": kind, "changes": changes, "warnings": list(dict.fromkeys(warnings)),
                "effect": preferences.effect() if kind == "dispatch_preferences" else adapters.effect(), "dispatch_ready": False if deferred else not blocked,
                "blocked_reason": blocked_reason}

    def apply(self, preview_id):
        if not isinstance(preview_id, str) or not 1 <= len(preview_id) <= 128:
            raise ConfigError("预览 ID 无效")
        with self._lock:
            plan = self._plans.pop(preview_id, None)
            if plan is None or time.monotonic() - plan.created >= 900:
                raise ConflictError("预览不存在、已使用或已过期")
            return self._apply_plan(plan)

    def prepare_missing_builtins(self, project=None):
        """维护入口 open 专用补缺；普通 context、预览与服务构造绝不触发创建。

        原生模板只落到用户级目录。本次明确项目已提供的同名定义也视为
        已存在，避免新增用户副本使原单一定义变成优先级未知的重复来源。
        缺失判定与 guard 共用包含该项目的完整快照，不扫描其他业务项目。
        复用现有事务与来源 CAS，不存公开 preview_id，也不修改模型、推理、
        调用偏好、启停或信任设置。
        """
        with self._lock:
            state = self._capture("codex", "project" if project is not None else "global", project)
            if state.preparation is None:
                raise ConfigError("显式 Codex 插件来源无法安全验证")
            writes = preparation.missing_plan(state.preparation, state, self.host_roots["codex"])
            # 回执区分当前明确项目已提供与其他保留项；两者都不修改。计数以
            # 模板名为单位，完整项目清单同样进入下面唯一计划的 CAS。
            project_names = {agent.document.name for agent in state.inventory.agents if agent.origin == "project"}
            project_provided = sum(item.name in project_names for item in state.preparation.candidates)
            preserved = len(state.preparation.candidates) - len(writes) - project_provided
            if not writes:
                # 幂等快路径连 storage 都不调用，避免已存在定义的 mtime 或目录受影响。
                return {"status": "unchanged", "created": 0, "preserved": preserved,
                        "project_provided": project_provided, "runtime_verified": False}
            result = self._apply_plan(_Plan(state, writes, time.monotonic(), "native_preparation"))
            if result.get("error_type") == "PermissionError":
                raise PermissionError("原生定义补齐因目录权限不足被拒绝")
            if result.get("error_type") in {"ConflictError", "BlockingIOError", "FileExistsError"}:
                raise ConflictError("原生定义补齐遇到并发变化")
            if (not result["saved"] or result.get("context_unavailable") or "context" not in result):
                raise ConfigError("原生定义补齐未完成，请检查权限或并发修改后重新打开")
            # 保存回执之外再核对实际文件字节与发现结果；不能把计划本身当成已创建证据。
            found = {row["source_path"] for row in result["context"]["roles"]}
            if any(str(item.path) not in found or storage.read(item.path).body != item.after for item in writes):
                raise ConflictError("原生定义补齐后回读不一致")
            return {"status": "created", "created": len(writes),
                    "preserved": preserved, "project_provided": project_provided, "runtime_verified": False}

    def rebind_builtins(self, project=None, confirm=None):
        """独立命令间使用内容绑定的预览摘要，预览无需服务、状态文件或写权限。"""
        with self._lock:
            state = self._capture("codex", "project" if project is not None else "global", project)
            host_root = self.host_roots["codex"]
            registered_local = preparation.registered_local_rebind(state.preparation, state.activation, host_root)
            writes, registered_local_used, roles = preparation.rebind_plan(
                state.preparation, state.inventory, host_root, registered_local=registered_local)
            # 摘要同时绑定物理来源、明确项目、完整清单及新前后像。两个命令
            # 各自读取当前状态，不能拿另一次预览的确认去应用新出现的候选。
            changes = [(item.role, item.before.revision(), hashlib.sha256(item.after).hexdigest()) for item in writes]
            confirmation = ["rebind-v1", state.preparation.id, state.preparation.revision, state.revision, changes]
            if registered_local_used is not None:
                # 跨市场角色还依赖登记侧物理修订，同字节替换也须重新确认。
                confirmation.append(registered_local_used.revision)
            revision = hashlib.sha256(json_bytes(confirmation)).hexdigest()
            summary = {"status": "preview", "roles": [item.role for item in writes], "revision": revision,
                       "inspection": self._rebind_inspection(state.preparation, roles)}
            if confirm is None:
                return summary
            if confirm != revision:
                raise ConflictError("重绑来源或清单已变化，请重新预览")
            if writes:
                result = self._apply_plan(_Plan(state, writes, time.monotonic(), "native_preparation",
                                                registered_local=registered_local_used))
                if result.get("error_type") in {"ConflictError", "BlockingIOError", "FileExistsError"}:
                    raise ConflictError("受管原生定义的重绑前像已变化，请重新预览")
                if not result["saved"]:
                    raise ConfigError("受管原生定义重绑未完整保存，请核对实际文件")
                if any(storage.read(item.path).body != item.after for item in writes):
                    raise ConflictError("受管原生定义保存后回读不一致")
            return {**summary, "status": "applied" if writes else "unchanged"}

    @staticmethod
    def _rebind_inspection(source, roles):
        return {"package_version": source.version, "package_sha256": source.provenance_sha256,
                "definitions": roles, "runtime_verified": False}

    def inspect_builtin_rebind(self, source, project=None):
        """只读角色和登记来源，避免取服务上下文或无关的调用偏好快照。"""
        path = absolute_path(project) if project is not None else None
        if path is not None:
            storage.project_identity(path)
        host_root = self.host_roots["codex"]
        found = inventory.discover("codex", self.home, path, host_roots=self.host_roots)
        active = activation.capture("codex", "project" if path is not None else "global", path, host_root,
                                    data_dir=self.data_dir, home=self.home if self._explicit_home else None,
                                    environment=self.environment, preparation_source=self.preparation_source)
        registration = preparation.registered_local_rebind(source, active, host_root)
        _, _, roles = preparation.rebind_plan(source, found, host_root, registered_local=registration)
        return self._rebind_inspection(source, roles)

    def _apply_plan(self, plan):
        """唯一事务通路；调用方持有服务锁，外部进程仍由原有完整 guard/CAS 防护。"""
        before = plan.before
        creating = any(item.before.body is None for item in plan.writes)
        track_created_directories = plan.kind in {"native_preparation", "dispatch_preferences"}
        created_directories = {}
        def guard(*, initial=False):
            # 每轮只刷新一次完整权威上下文，来源 CAS 与目录/文件 CAS 必须
            # 使用同一轮观察。另行先读来源再忽略 now.preparation，既重复
            # 读取，也可能让先前有效的来源掩盖这次回读已失效或换修订的事实。
            now = self._capture(before.host, before.scope, before.project)
            # 自有用户目录创建可归一化，明确项目根身份绝不能随之被忽略。
            if now.project_identity != before.project_identity:
                raise ConflictError("明确项目目录在保存期间变化")
            if plan.kind == "native_preparation":
                if now.preparation is None or now.preparation.revision != before.preparation.revision:
                    raise ConflictError("准备来源在预览后变化，请重新预览")
                if plan.registered_local is not None:
                    registered_local = preparation.registered_local_rebind(
                        now.preparation, now.activation, self.host_roots[before.host])
                    if registered_local != plan.registered_local:
                        raise ConflictError("登记的本地准备来源在预览后变化，请重新预览")
            if plan.catalog_stamp is not None:
                fresh = model_catalog.source_stamp(self.host_roots[before.host], before.project, self.environment, host=before.host)
                if fresh != plan.catalog_stamp:
                    raise ConflictError("模型目录来源在预览后变化，请刷新后重新预览")
            # 首次 mkdir 是 storage 已核实目录链后的自有变化。其余文件、
            # 安装身份、继承来源仍逐次检查；目标父目录由 storage 的原链
            # 前像检查及全程持有的 no-follow 描述符负责，不能被普通回读替代。
            same = now.revision == before.revision
            if creating and not initial:
                # 只放行 storage 以排他 rename 创建、且 inode 与空目录都已
                # 核实的自身目录变化；并发加入的文件/来源仍改变完整清单摘要。
                if track_created_directories:
                    # 用户级首次 mkdir 也会改变项目快照中的用户继承目录链。
                    # 仅凭 storage 的自有 inode 证据还原 missing 边界，完整项目
                    # 目录、启停内容、偏好与同名清单仍参加同一轮 CAS。
                    normalized_activation = copy.copy(now.activation)
                    normalized_activation.directories = {
                        path: preparation.directory_stamp_before_own_creation(
                            path, stamp, before.activation.directories.get(path, ()), created_directories)
                        for path, stamp in now.activation.directories.items()}
                    normalized_preferences = replace(now.preferences,
                        parent_stamp=preparation.directory_stamp_before_own_creation(
                            now.preferences.path.parent, now.preferences.parent_stamp,
                            before.preferences.parent_stamp, created_directories))
                    same = (preparation.inventory_revision(now.inventory, created_directories) == before.inventory.revision()
                            and normalized_activation.revision() == before.activation.revision()
                            and normalized_preferences.revision() == before.preferences.revision())
                else:
                    same = (now.inventory.revision() == before.inventory.revision()
                            and now.activation.revision(include_target_parent=False)
                            == before.activation.revision(include_target_parent=False)
                            and now.preferences.revision(include_parent=False) == before.preferences.revision(include_parent=False))
            if not same:
                raise ConflictError("原生 Agent 来源在预览后变化，请重新预览")
            for item in plan.writes:
                if item.role == "workflow_activation":
                    activation_codecs.parse(before.host, item.after)
                elif item.role == "dispatch_preferences":
                    preferences.contract.parse_document(item.after, before.host)
                else:
                    codecs.parse(before.host, item.after)
        guard(initial=True)
        result = (storage.write_batch(plan.writes, guard, created_directories=created_directories)
                  if track_created_directories else storage.write_batch(plan.writes, guard))
        effect_factory = preferences.effect if plan.kind == "dispatch_preferences" else adapters.effect
        response = {**result, "effect": effect_factory(saved=result["saved"],
                    published=result["published"] or result.get("namespace_touched", False))}
        try:
            response["context"] = self.context(before.host, before.scope, before.project)
        except (ValueError, OSError):
            # 发布结果和恢复资料比刷新展示更重要；回读失败不能掩盖已发生的
            # 部分写入，也不能要求调用方重复提交已经消费的同一计划。
            response.update(context_unavailable=True,
                            context_diagnostic="Native files could not be reread safely; preserve per-agent save and recovery results before refreshing.")
        return response

    def catalog(self, host, project=None):
        state = self._capture(host, "project" if project is not None else "global", project,
                              allow_malformed_preferences=True)
        if host == "claude":
            try:
                observed = observe_claude_version(self.environment)
            except (OSError, ValueError):
                observed = {"status": "probe_failed", "version": None}
            self._version_status[host] = observed["status"]
            if observed["version"] is None:
                self._versions.pop(host, None)
            else:
                self._versions[host] = observed["version"]
        try:
            result = model_catalog.discover(host, self.host_roots[host], state.project, self.environment)

        except (ValueError, OSError, TypeError, RecursionError):
            result = {"host": host, "status": "failed", "models": [], "notes": ["Official model discovery failed; native saved values remain visible."], "runtime_verified": False}
        self._catalogs[(host, str(state.project))] = copy.deepcopy(result)
        result = {**result, "models": copy.deepcopy(result["models"]), "capabilities": self._capabilities(state)}
        known = {row["id"] for row in result["models"]}
        for agent in state.inventory.agents:
            model = agent.document.fields.get("model")
            if model and model not in known:
                result["models"].append({"id": model, "label": model, "source": "saved_native_definition_unverified", "efforts": [], "efforts_verified": False})
                known.add(model)
        return result

    def resolve_subagent(self, host, role, project=None):
        if not isinstance(role, str) or not re.fullmatch(r"agent_[0-9a-f]{64}", role):
            raise ConfigError("必须使用发现清单中的 opaque Agent ID")
        state = self._capture(host, "project" if project is not None else "global", project,
                              allow_malformed_preferences=True)
        agent = next((agent for agent in state.inventory.agents if agent.id == role), None)
        if agent is None:
            raise ConfigError("Agent ID 不属于当前发现清单")
        row = self._row(agent, state.scope, complete=state.inventory.complete)
        result = {"host": host, **row,
                  **adapters.invocation(host, agent.invoke_name, agent.document.fields,
                                        version=self._versions.get(host), definition_status=agent.definition_status,
                                        resolution_complete=state.inventory.complete and agent.invoke_name_verified),
                  "capabilities": self._capabilities(state), "effect": adapters.effect(),
                  "warnings": ["Named invocation relies on the official host discovering this exact definition. Managed policy and the current session remain unobserved."]}
        if state.preferences.document is not None:
            return result
        issue = preferences.diagnostic(state.preferences.path)
        return {**self._read_only_definition(result, issue), "dispatch": {}, "diagnostics": [issue]}
