/* 原生 Agent 配置页面：请求协议、草稿状态和 DOM 展示分别在本文件的三个边界内维护。
 * 连接模块仅在会话存储中保留短期派生凭据；不根据 Agent 名字推断权限，不把保存成功当作运行收据。 */
(() => {
  "use strict";

  const HOSTS = ["codex", "claude", "antigravity"];
  const HOST_LABELS = { codex: "Codex", claude: "Claude Code", antigravity: "Antigravity" };
  const FIELDS = ["model", "effort"];
  const FIELD_LABELS = { model: "模型", effort: "推理级别" };
  const ACTIVATION_STATES = ["inherit", "enabled", "disabled"];
  const ACTIVATION_LABELS = { inherit: "继承（无本层覆盖）", enabled: "启用", disabled: "停用", unknown: "未知" };
  const activationLabel = value => ACTIVATION_LABELS[value] || "未知";
  const SOURCE_LABELS = { host: "宿主", host_unresolved: "宿主默认未观察", host_default: "宿主默认", global: "用户级", user: "用户级", project: "项目", plugin: "插件", default: "通用默认", configured: "历史偏好", user_default: "用户通用", user_agent: "用户该 Agent", project_default: "项目通用", project_agent: "项目该 Agent" };
  const DEFINITION_LABELS = { shadowed: "被其他来源遮蔽", ambiguous: "定义存在歧义", disabled: "已禁用", installation_observed: "仅观察到安装，启用状态未知", effective_in_discovered_sources: "在已发现来源中生效，会话加载未验证" };
  const SAVE_LABELS = { saved: "已保存", published_location_unknown: "新内容已发布，目标当前位置未核实", not_written: "未写入", rolled_back: "已回滚并恢复前像内容", rolled_back_location_unknown: "已恢复前像内容，目标当前位置未核实", rollback_conflict: "回滚冲突，已保留相关对象与资料", rolled_back_durability_unverified: "已恢复可见前像内容，磁盘耐久性未验证", recovery_required: "需要人工检查保留资料" };
  const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const own = (value, key) => Object.prototype.hasOwnProperty.call(value, key);
  const locationKey = location => JSON.stringify([location.host, location.scope, location.scope === "project" ? location.project : null]);
  const sourceLabel = value => SOURCE_LABELS[value] || (typeof value === "string" && value ? value : "来源未提供");
  const fieldValue = value => value === null || value === undefined ? "删除本层覆盖" : value === "inherit" ? "直接跟随宿主（inherit）" : value;
  const INVOCATION_REASON_COPY = new Map([
    ["This definition is shadowed, ambiguous, disabled, or plugin enablement is unobserved.", "当前定义可能被其他来源遮蔽、存在歧义、已停用，或插件启用状态尚未核实"],
    ["Native discovery or the invocation namespace is incomplete; a unique official named definition cannot be confirmed.", "原生发现结果或调用命名空间不完整，无法确认唯一可按名称调用的宿主定义"],
    ["The invoke_subagent argument schema is unobserved; no invocation model parameter is invented.", "尚未核实 Antigravity 的 invoke_subagent 参数结构，无法确认调用模型参数"],
    ["Full Claude model IDs are valid in native definitions, but the Agent call model override accepts aliases only.", "原生定义可使用完整 Claude 模型 ID，Agent 单次调用的模型覆盖只接受别名"],
    ["The native effort is outside the observed spawn_agent reasoning_effort enum; only the named definition is used.", "原生推理级别超出已观察到的 spawn_agent reasoning_effort 取值范围，按名称调用时沿用原生定义"],
    ["The optional per-invocation effort override requires an observed Claude Code >= 2.1.292; the native definition effort remains independently writable.", "单次调用覆盖推理级别要求已确认 Claude Code 版本为 2.1.292 或更高，原生定义的写入权限独立判定"],
  ]);
  // 服务以分号拼接多条原因，单条原因也可能包含分号。按完整的已知原文匹配，保留未知内容。
  const INVOCATION_REASON_PATTERN = new RegExp("(^|; )(" +
    [...INVOCATION_REASON_COPY.keys()].map(reason => reason.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") +
    ")(?=$|; )", "g");
  function invocationReasonText(value) {
    return typeof value === "string" ? value.replace(INVOCATION_REASON_PATTERN,
      (_, separator, reason) => separator + INVOCATION_REASON_COPY.get(reason)) : "";
  }

  class ApiError extends Error {
    constructor(code, message, status = 0) { super(message); this.code = code; this.status = status; }
  }

  function applyReceiptContract(value, status = 0) {
    const optionalBoolean = (record, key) => !own(record, key) || typeof record[key] === "boolean";
    const mode = value => Number.isInteger(value) && value >= 0 && value <= 0o7777;
    const path = value => typeof value === "string" && value.startsWith("/") && !/[\x00-\x1f]/.test(value);
    const locationStatus = value => ["verified_at_finalization", "unknown"].includes(value);
    const identity = value => value === null || (Array.isArray(value) && value.length >= 2 && value.every(Number.isInteger) && value[0] >= 0 && value[1] >= 0);
    // unknown 必须配合空当前位置和原声明位置；既不能把旧路径继续渲染成可定位，
    // 也不能接受只给 null 而没有可解释位置状态的任意错误正文。
    const recoveryLocation = row => row.location_status === "unknown" ? row.backup === null && path(row.declared_backup) :
      path(row.backup) && (!own(row, "location_status") || locationStatus(row.location_status)) &&
      (!own(row, "declared_backup") || path(row.declared_backup));
    // HTTP 成功和明确失败共用同一收据边界。恢复路径只能按文字展示，不能据此发起文件操作；
    // isolated_object 可能是外部对象，摘要可为 null，权限数字只作为服务端报告的只读证据。
    if (!object(value) || typeof value.saved !== "boolean" || !object(value.effect) ||
        ["partial_failure", "published", "namespace_touched", "temporary_visibility_gap", "context_unavailable", "finalization_failed"].some(key => !optionalBoolean(value, key)) ||
        (own(value, "retention_policy") && typeof value.retention_policy !== "string") ||
        (own(value, "finalization_error_type") && typeof value.finalization_error_type !== "string") ||
        (own(value, "cleanup_pending_location_status") && !locationStatus(value.cleanup_pending_location_status)) ||
        ["saved", "pending_reload", "runtime_verified"].some(key => !optionalBoolean(value.effect, key)) ||
        (own(value, "results") && (!Array.isArray(value.results) || value.results.some(row => !object(row) || typeof row.role !== "string" || typeof row.status !== "string"))) ||
        (own(value, "recovery") && (!Array.isArray(value.recovery) || value.recovery.some(row => !object(row) || typeof row.role !== "string" || !path(row.target) || !recoveryLocation(row) ||
          (own(row, "sha256") && row.sha256 !== null && (typeof row.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(row.sha256))) ||
          ["kind", "sha256_semantics", "retention", "object_role"].some(key => own(row, key) && typeof row[key] !== "string") ||
          !optionalBoolean(row, "content_may_change") || ["observed_identity", "container_identity"].some(key => own(row, key) && !identity(row[key])) ||
          (own(row, "container_mode") && !mode(row.container_mode)) ||
          (own(row, "original_mode") && row.original_mode !== null && !mode(row.original_mode))))) ||
        (own(value, "cleanup_pending") && (!Array.isArray(value.cleanup_pending) || value.cleanup_pending.some(item => !path(item))))) {
      throw new ApiError("invalid_response", "保存回执格式无效，草稿已保留；请重新读取配置后确认。", status);
    }
    // 首次创建失败也可能已经留下真实目录或文件；只读展示核心收据，不据路径提供删除/回滚操作。
    // location_status=unknown 时目标只能标作原声明位置，不能冒称文件仍在该路径。
    if ((own(value, "created_directories") && (!Array.isArray(value.created_directories) || value.created_directories.some(item => !path(item)))) ||
        (own(value, "created_files") && (!Array.isArray(value.created_files) || value.created_files.some(row => !object(row) ||
          typeof row.role !== "string" || !path(row.target) || row.before_absent !== true || typeof row.published !== "boolean" ||
          !identity(row.observed_identity) || !locationStatus(row.location_status) || typeof row.recovery_action !== "string")))) {
      throw new ApiError("invalid_response", "首次创建收据格式无效，草稿已保留；请重新读取配置。", status);
    }
    if (value.context) value.context = contextContract(value.context);
    else if (value.saved && !applyFailed(value) && value.context_unavailable !== true) {
      throw new ApiError("invalid_response", "保存状态缺少配置回读，请重新读取后确认。", status);
    }
    return value;
  }

  function rollbackNotice(target, receipt, view) {
    // 同版本可有不同构建，必须用预检时的完整摘要核对发布回执与独立回读。
    if (typeof target !== "string" || !/^[a-f0-9]{64}$/.test(target) ||
        receipt?.status !== "rolled_back" || receipt.active?.sha256 !== target ||
        view?.status !== "ready" || view.active?.sha256 !== target || !view.active.version) {
      return "未能确认生效构建与回滚目标一致，请刷新版本并重新核验。";
    }
    return "已回滚到 " + view.active.version + " · " + target;
  }

  function applyFailed(value) {
    // 第一次正式发布被外部文件阻止时 partial_failure 仍可能为 false，但命名空间已变动、
    // 恢复证据已产生。saved、错误、逐项状态和恢复/清理资料必须共同决定后续恢复流程。
    return value.saved !== true || value.partial_failure === true || value.effect?.saved === false || own(value, "error") ||
      (value.results || []).some(row => row.status !== "saved");
  }
  function applyNeedsAttention(value) {
    // 成功发布也可以正常保留原inode与不可变前像。保留资料需要展示，不能据其存在宣称失败。
    return applyFailed(value) || Boolean(value.recovery?.length) || Boolean(value.cleanup_pending?.length);
  }

  function savedReadbackNotice(value) {
    if (value.context || value.context_unavailable !== true || applyFailed(value)) return null;
    return { text: "配置已保存，回读失败。草稿已保留，请关闭结果后重新读取。", tone: "warning" };
  }

  function previewNotices(value, kind) {
    const activation = kind === "workflow_activation";
    const preferences = kind === "dispatch_preferences";
    const effect = activation ? "保存后待新会话加载，当前会话保留已加载的上下文。实际运行未验证。" :
      preferences ? "供后续派发读取，当前会话保持原配置。工具参数、原生定义优先级和实际运行仍须宿主确认。" :
        "宿主需重新加载或发现定义，实际运行未验证。跨文件系统保存多份文件时，崩溃可能只留下部分更改。";
    // 预览接口把通用效果和能力信息也放在 warnings。只折叠已有说明覆盖的已知原文，
    // 避免吞掉服务后来新增的警告；调用偏好的 false 表示等待映射，不能当成原生派发受阻。
    const covered = preferences ? [
      "调用偏好保存后供下一次派发前只读解析；实际工具参数、原生完整定义优先级与模型执行仍须宿主确认。",
    ] : activation ? [
      "保存只改变原生配置；新会话加载与实际工作流运行仍未验证。",
      "停用后请保留独立配置工具的重新打开命令及官方恢复步骤；当前会话已经加载的上下文不会被清除。",
    ] : ["Native files are saved directly; current-session loading and actual execution are unverified."];
    covered.push("Reasoning capability metadata was observed; actual model execution remains unverified.");
    const capabilityWarnings = new Map([
      ["Model and effort capability are unverified; saving a definition does not verify execution.", "当前模型或推理能力未核实。"],
      ["Model capability remains unverified for this definition.", "当前模型或推理能力未核实。"],
      ["Model capability source is unavailable; capability remains unverified.", "模型能力来源不可读，当前能力未核实。"],
      ["Reset clears model/effort only in writable definitions of the selected scope; plugin assets and agent bodies are preserved.", "只清除本范围可写定义的模型与推理字段，保留其余原生定义内容。"],
    ]);
    const warnings = [...new Set(value.warnings.map(String)
      .filter(warning => !covered.includes(warning))
      .map(warning => capabilityWarnings.get(warning) || warning))];
    if (activation || preferences || value.dispatch_ready === true) return { effect, warnings };
    if (value.dispatch_ready !== false) return { effect, warnings, status: "派发状态未知。", tone: "info" };
    const reason = invocationReasonText(value.blocked_reason) || "服务未提供原因，请重新读取。";
    return { effect, warnings, status: "可保存配置。当前派发受阻：" + reason, tone: "warning" };
  }

  function contextContract(value) {
    // 先核验当前界面实际消费的必需字段；新增的来源/权限字段保留原样，不猜测其含义。
    if (!object(value) || !HOSTS.includes(value.host) || !["global", "project"].includes(value.scope) ||
        typeof value.revision !== "string" || !Array.isArray(value.roles) || !object(value.capabilities)) {
      throw new ApiError("invalid_response", "配置服务返回了无法识别的数据，请重新读取。");
    }
    const identifiers = new Set();
    for (const row of value.roles) {
      if (!object(row) || typeof row.role !== "string" || !row.role || identifiers.has(row.role) ||
          !object(row.overrides) || !object(row.effective) || !object(row.sources) ||
          FIELDS.some(field => own(row.overrides, field) && typeof row.overrides[field] !== "string")) {
        throw new ApiError("invalid_response", "Agent 配置行无效；已保留当前草稿。");
      }
      identifiers.add(row.role);
    }
    if (own(value, "dispatch_preferences")) preferenceContract(value.dispatch_preferences);
    if (own(value, "workflow_activation")) {
      activationContract(value.workflow_activation);
      if (value.workflow_activation.scope !== value.scope) throw new ApiError("invalid_response", "工作流配置范围不一致，草稿已保留。");
    }
    return value;
  }

  function mcpContextContract(value, location) {
    contextContract(value);
    const expectedHost = ["codex", "antigravity"].includes(value.host);
    const expectedProject = value.scope === "project" ? globalThis.ConsoleConnection.validProject(value.project) : value.project === null;
    const sameLocation = !location || (value.host === location.host && value.scope === location.scope &&
      (value.scope === "global" || value.project === location.project));
    if (!expectedHost || !expectedProject || !sameLocation) {
      throw new ApiError("invalid_response", "宿主返回的配置范围不一致，草稿已保留。");
    }
    return value;
  }

  function preferenceEmptyState(context, loading, embedded = false) {
    if (loading) return "正在读取当前平台的 Agent…";
    if (!context) return embedded ? "配置尚未载入。请重新读取。" : "配置尚未载入。请在诊断中重新读取，或检查项目路径。";
    if (!context.dispatch_preferences) return embedded ? "当前无法编辑调用偏好。可转到「原生定义」查看。" :
      "当前无法编辑调用偏好。请在「诊断与帮助」查看原因，或转到「原生定义」查看。";
    return "未发现独立调用身份。仍可在上方编辑通用默认。";
  }

  function preferenceContract(value) {
    // 调用身份、可写权限与运行能力分别校验，dispatch_ready=false 不能被解释为禁止保存。
    if (!object(value) || value.status !== "ready" || !object(value.capabilities) || !Array.isArray(value.targets) || value.runtime_verified !== false) {
      throw new ApiError("invalid_response", "调用偏好数据无效，草稿已保留，请重新读取。");
    }
    const ids = new Set();
    for (const row of value.targets) {
      if (!object(row) || typeof row.target !== "string" || !row.target || ids.has(row.target) ||
          !object(row.overrides) || !object(row.effective) || !object(row.sources) || typeof row.writable !== "boolean" ||
          FIELDS.some(field => own(row.overrides, field) && typeof row.overrides[field] !== "string")) {
        throw new ApiError("invalid_response", "调用偏好目标无效，未更新编辑入口。");
      }
      ids.add(row.target);
    }
    if (!ids.has("*")) throw new ApiError("invalid_response", "调用偏好缺少通用默认目标，请重新读取。");
    return value;
  }

  // 候选目录与保存的历史值分开。Claude 调用覆盖只接受 alias，AGY 子代理只接受 tier；
  // 会话完整 ID 即使在本机目录出现，也不能混进另一个参数合同。
  function modelCandidates(context, catalog, preference = false) {
    const caps = preference ? context?.dispatch_preferences?.capabilities : context?.capabilities;
    const values = new Map();
    const aliases = caps?.model_aliases || [];
    const tiers = caps?.model_tiers || [];
    for (const id of [...aliases, ...tiers]) values.set(id, {id, label:id, source:"documented_parameter_contract"});
    const rows = preference && context?.host === "antigravity" ? catalog?.subagent_models || [] : catalog?.models || [];
    for (const row of rows) {
      if (preference && caps?.model_format === "alias" && !aliases.includes(row.id)) continue;
      if (preference && caps?.model_format === "tier" && !tiers.includes(row.id)) continue;
      if (row.usage === "session_only") continue;
      values.set(row.id, row);
    }
    return [...values.values()];
  }
  function effortOptions(context, catalog, model, preference = false) {
    const caps = preference ? context?.dispatch_preferences?.capabilities : context?.capabilities;
    if (caps?.effort === false) return {values:[], verified:true, note:"当前平台不支持独立推理级别；已有值保留，可清除。"};
    const selected = modelCandidates(context, catalog, preference).find(row => row.id === model);
    if (selected?.efforts_verified === true) return {values:selected.efforts || [], verified:true, note:"推理档位来自当前模型的本机目录元数据，实际运行未验证。"};
    // 未知能力只能显示工具合同允许的值并明确标记，不能把其他模型的档位并集当作本模型能力。
    return {values:caps?.efforts || [], verified:false, note:"当前模型的推理能力未核实；以下为工具合同候选，保存后仍须确认调用支持。"};
  }

  function activationContract(value) {
    // 启停是独立协议，未知值绝不能按“启用”回退；可写身份完全以核心的明确报告为准。
    const nullableString = value => value === null || typeof value === "string";
    if (!object(value) || typeof value.supported !== "boolean" || typeof value.writable !== "boolean" ||
        ![...ACTIVATION_STATES, "unknown"].includes(value.state) ||
        !["enabled", "disabled", "unknown"].includes(value.effective_state) ||
        !["enabled", "disabled", "unknown"].includes(value.inherited_state) ||
        !nullableString(value.plugin_id) || !nullableString(value.source_path) || !nullableString(value.inherited_source) ||
        !["global", "project"].includes(value.scope) || value.runtime_verified !== false ||
        !Array.isArray(value.diagnostics) || value.diagnostics.some(row => !object(row) || typeof row.code !== "string" || typeof row.message !== "string") ||
        !object(value.recovery) || typeof value.recovery.open_command !== "string" ||
        !Array.isArray(value.recovery.official_steps) || value.recovery.official_steps.some(step => typeof step !== "string") ||
        !nullableString(value.recovery.documentation_url) || !nullableString(value.read_only_reason) ||
        (value.writable && (!value.supported || !value.plugin_id || !value.source_path || value.state === "unknown"))) {
      throw new ApiError("invalid_response", "工作流启停数据无效，草稿已保留，请重新读取。");
    }
    return value;
  }

  class ModelApi {
    constructor(token, fetcher = globalThis.fetch.bind(globalThis), timeout = 45000) {
      this.token = token; this.fetcher = fetcher; this.timeout = timeout; this.connection = null; this.onInvalidConnection = null;
    }
    async callMcp(name, args, signal) {
      let result;
      try { result = await this.mcp.call(name, args, signal); }
      catch (error) { throw new ApiError(error.code, error.message); }
      // 管理工具的详情与确认令牌仅从当前应用的私有回包读取。
      const value = ["task_view","version_view","version_rollback"].includes(name)
        ? result?._meta?.management : result?.structuredContent;
      if (result?.isError === true) {
        const code = typeof value?.error?.code === "string" ? value.error.code : "request_failed";
        const failure = new ApiError(code, typeof value?.error?.message === "string" ? value.error.message : "宿主配置请求未完成。");
        if (name === "model_settings_apply" && ["partial_failure", "save_failed"].includes(code)) {
          // 文件发布前也可能已移动原件并留下恢复资料，须保留非部分发布的失败收据。
          if (value.saved !== false || value.partial_failure !== (code === "partial_failure")) {
            throw new ApiError("invalid_response", "保存结果与宿主状态不一致，草稿已保留；请重新读取配置。");
          }
          failure.receipt = applyReceiptContract(value);
        }
        throw failure;
      }
      if (!object(value) || (own(result, "isError") && result.isError !== false)) {
        throw new ApiError("invalid_response", "宿主返回配置数据格式无效。草稿已保留。");
      }
      return value;
    }
    async request(path, body, signal, errorReceipt) {
      // 会话交换与首次健康校验由连接模块启动；其余请求均在唯一请求边界核验绝对期限。
      if (this.connection && !["/api/session", "/api/health"].includes(path)) {
        try { this.connection.authorize(); }
        catch (error) { this.onInvalidConnection?.(); throw error; }
      }
      if (!this.token) throw new ApiError("authentication", "连接令牌缺失。请回到宿主主会话，显式运行 xy-workflow:xy-config Skill 重新打开配置页。");
      const controller = new AbortController();
      let timedOut = false;
      const cancel = () => controller.abort();
      if (signal?.aborted) cancel();
      else signal?.addEventListener("abort", cancel, { once: true });
      const timer = setTimeout(() => { timedOut = true; controller.abort(); }, this.timeout);
      try {
        const headers = { Authorization: "Bearer " + this.token, Accept: "application/json" };
        if (body !== undefined) headers["Content-Type"] = "application/json";
        const response = await this.fetcher(path, { method: body === undefined ? "GET" : "POST", headers,
          body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal,
          cache: "no-store", credentials: "omit", redirect: "error" });
        let value;
        try { value = await response.json(); }
        catch (_) { throw new ApiError("invalid_response", "配置服务返回格式异常，请重新读取。", response.status); }
        if (!response.ok) {
          const error = object(value?.error) ? value.error : {};
          const code = typeof error.code === "string" ? error.code : "request_failed";
          const message = response.status === 401 || response.status === 403 ? "连接验证失败。请回到宿主主会话，显式运行 xy-workflow:xy-config Skill 重新打开配置页。" :
            typeof error.message === "string" ? error.message : "请求未完成，请重试。";
          const failure = new ApiError(code, message, response.status);
          if ([401, 403].includes(response.status) && this.connection) {
            this.connection.clear(); this.onInvalidConnection?.();
          }
          // 错误正文也可能携带核心已发生写入的正式收据；由所属业务API显式识别与校验，
          // 普通鉴权/冲突错误不获得恢复收据，不能借任意错误JSON冒充保存结果。
          const receipt = errorReceipt?.(value, response.status, code);
          if (receipt !== undefined) failure.receipt = receipt;
          throw failure;
        }
        if (!object(value)) throw new ApiError("invalid_response", "配置服务返回数据无效。");
        return value;
      } catch (error) {
        if (error instanceof ApiError) throw error;
        if (signal?.aborted) throw new ApiError("cancelled", "请求已取消。");
        throw new ApiError(timedOut ? "timeout" : "network", timedOut ? "请求超时。草稿已保留，请稍后重试。" : "无法连接本机配置服务。草稿已保留，请确认服务仍在运行。");
      } finally {
        clearTimeout(timer); signal?.removeEventListener("abort", cancel);
      }
    }
    async context(location, signal) {
      if (this.mcp) {
        return mcpContextContract(await this.callMcp("model_settings_context", location ? {scope:location.scope} : {}, signal), location);
      }
      const query = new URLSearchParams({ host: location.host, scope: location.scope });
      if (location.scope === "project") query.set("project", location.project);
      return contextContract(await this.request("/api/context?" + query, undefined, signal));
    }
    management(location, action, signal, confirm = null) {
      const {host, scope, project} = location;
      const args = {scope, ...(confirm ? {confirm} : {})};
      if (this.mcp) return this.callMcp(action, args, signal);
      const body = {host, ...args, ...(scope === "project" ? {project} : {})};
      if (action === "version_rollback") return this.request("/api/version-rollback", body, signal);
      return this.request("/api/" + action.replace("_", "-") + "?" + new URLSearchParams(body), undefined, signal);
    }
    async catalog(location, signal) {
      let value;
      if (this.mcp) value = await this.callMcp("model_settings_catalog", {scope:location.scope}, signal);
      else {
        const query = new URLSearchParams({ host: location.host });
        if (location.scope === "project") query.set("project", location.project);
        value = await this.request("/api/catalog?" + query, undefined, signal);
      }
      if (!Array.isArray(value.models) || value.models.some(row => !object(row) || typeof row.id !== "string")) {
        throw new ApiError("invalid_response", "模型目录格式无效，已保留已有候选与选择。");
      }
      return value;
    }
    previewRequest(body, signal) {
      if (!this.mcp) return this.request("/api/preview", body, signal);
      const {scope, revision, edits, dispatch_preferences:preferences} = body;
      if (body.reset || preferences?.reset) throw new ApiError("invalid_input", "此设置页不支持清除整个范围。");
      const changes = preferences ? {dispatch_preferences:{edits:preferences.edits}} : {edits};
      return this.callMcp("model_settings_preview", {scope, revision, ...changes}, signal);
    }
    async preview(location, revision, edits, reset, signal) {
      const body = { host: location.host, scope: location.scope, revision, edits };
      if (location.scope === "project") body.project = location.project;
      if (reset) body.reset = true;
      const value = await this.previewRequest(body, signal);
      if (typeof value.preview_id !== "string" || !Array.isArray(value.changes) ||
          value.changes.some(row => !object(row) || typeof row.role !== "string" || !FIELDS.includes(row.field)) ||
          !Array.isArray(value.warnings) || !object(value.effect)) {
        throw new ApiError("invalid_response", "变更预览格式无效，未执行保存。");
      }
      return value;
    }
    async previewPreferences(location, revision, edits, reset = false, signal) {
      // 三种事务互斥：本入口不携带外层 edits/reset 或 workflow_activation，连空值也不发送。
      const body = {host:location.host, scope:location.scope, revision, dispatch_preferences:{edits, reset}};
      if (location.scope === "project") body.project = location.project;
      const value = await this.previewRequest(body, signal);
      if (typeof value.preview_id !== "string" || !Array.isArray(value.changes) ||
          value.changes.some(row => !object(row) || typeof row.target !== "string" || !FIELDS.includes(row.field)) ||
          !Array.isArray(value.warnings) || value.effect?.kind !== "dispatch_preferences" || value.effect.runtime_verified !== false) {
        throw new ApiError("invalid_response", "调用偏好预览格式无效，未执行保存。");
      }
      return value;
    }
    async previewActivation(location, revision, state, signal) {
      if (this.mcp) throw new ApiError("invalid_input", "此设置页不支持工作流启停。");
      if (!ACTIVATION_STATES.includes(state)) throw new ApiError("invalid_input", "请选择继承、启用或停用。");
      // 服务端拒绝混合 edits/reset，包括空对象和 false；专用入口从构造时保证请求互斥。
      const body = { host: location.host, scope: location.scope, revision, workflow_activation: { state } };
      if (location.scope === "project") body.project = location.project;
      const value = await this.request("/api/preview", body, signal);
      if (typeof value.preview_id !== "string" || !Array.isArray(value.changes) ||
          value.changes.some(row => !object(row) || row.kind !== "workflow_activation" || row.field !== "enabled" ||
            row.scope !== location.scope || typeof row.source_path !== "string" || typeof row.plugin_id !== "string" ||
            !ACTIVATION_STATES.includes(row.before) || !ACTIVATION_STATES.includes(row.after) ||
            !["enabled", "disabled", "unknown"].includes(row.effective_before) || !["enabled", "disabled", "unknown"].includes(row.effective_after)) ||
          !Array.isArray(value.warnings) || !object(value.effect)) {
        throw new ApiError("invalid_response", "工作流启停预览格式无效，未执行保存。");
      }
      return value;
    }
    async apply(previewId, location) {
      if (this.mcp) {
        try {
          const receipt = applyReceiptContract(await this.callMcp("model_settings_apply", {preview_id:previewId}));
          if (receipt.context) mcpContextContract(receipt.context, location);
          return receipt;
        } catch (error) {
          if (error.receipt?.context) mcpContextContract(error.receipt.context, location);
          throw error;
        }
      }
      const value = await this.request("/api/apply", { preview_id: previewId }, undefined, (body, status, code) => {
        if (status !== 409 || code !== "partial_failure") return undefined;
        const receipt = applyReceiptContract(body, status);
        if (receipt.saved !== false || receipt.partial_failure !== true) {
          throw new ApiError("invalid_response", "失败回执与HTTP状态不一致，草稿已保留；请重新读取配置。", status);
        }
        return receipt;
      });
      return applyReceiptContract(value);
    }
  }

  class FieldDraft {
    constructor(location) {
      this.location = { ...location }; this.context = null; this.edits = new Map();
      this.selected = new Set(); this.catalog = null; this.catalogFailure = null; this.conflicted = false;
    }
    row(identifier) { return this.context?.roles.find(row => row.role === identifier); }
    value(identifier, field) {
      const changes = this.edits.get(identifier);
      return changes && own(changes, field) ? changes[field] : this.row(identifier)?.overrides[field] ?? null;
    }
    set(identifier, field, raw) {
      const row = this.row(identifier);
      if (!row || row.writable !== true || !FIELDS.includes(field)) return;
      const value = raw === "" || raw === null ? null : raw;
      const changes = { ...this.edits.get(identifier) };
      if (value === (row.overrides[field] ?? null)) delete changes[field];
      else changes[field] = value;
      if (Object.keys(changes).length) this.edits.set(identifier, changes);
      else this.edits.delete(identifier);
    }
    accept(context, clear = false) {
      this.context = context;
      // 一类操作保存成功只能清除自己的草稿；另一类草稿应在新 revision 上继续保留。
      // 重新读取只更新基线；保留用户明确改过的字段，避免冲突恢复时丢失草稿。
      const previous = clear === true || clear === "model" ? [] : [...this.edits].map(([id, fields]) => [id, { ...fields }]);
      this.edits.clear();
      for (const [id, fields] of previous) {
        // 已消失或变为只读的 Agent 保留草稿供用户看到并明确放弃，绝不静默保存到别的 ID。
        if (!this.row(id) || this.row(id).writable !== true) this.edits.set(id, fields);
        else for (const [field, value] of Object.entries(fields)) this.set(id, field, value);
      }
      this.selected = new Set([...this.selected].filter(id => this.row(id)?.writable === true));
      this.conflicted = false;
    }
    get dirty() { return this.edits.size > 0; }
    get anyDirty() { return this.dirty; }
    get count() { return [...this.edits.values()].reduce((total, fields) => total + Object.keys(fields).length, 0); }
    get unavailableEdits() { return [...this.edits.keys()].filter(id => this.row(id)?.writable !== true); }
    payload() {
      // null 原样发送是删除覆盖；inherit 原样发送是显式宿主继承，两者不能合并。
      return Object.fromEntries([...this.edits].map(([id, fields]) => [id, { ...fields }]));
    }
    clear() { this.edits.clear(); this.conflicted = false; }
  }

  class Draft extends FieldDraft {
    constructor(location) {
      super(location);
      this.activation = new ActivationDraft(); this.preferences = new FieldDraft(location);
      this.lastSave = "尚未在本页保存"; this.receipt = null; this.catalogStamp = null; this.catalogAttempt = null;
    }
    accept(context, clear = false) {
      super.accept(context, clear);
      this.activation.accept(context.workflow_activation, clear === "workflow_activation");
      // UI 内部沿用字段编辑器，但 target 始终保持服务端原生调用身份，绝不映射为伪造 Agent。
      const value = context.dispatch_preferences;
      this.preferences.accept({roles:(value?.targets || []).map(row => ({...row, role:row.target})), capabilities:value?.capabilities || {}}, clear === "dispatch_preferences");
    }
    get anyDirty() { return this.dirty || this.activation.dirty || this.preferences.dirty; }
  }

  class ActivationDraft {
    constructor() { this.saved = null; this.edit = null; }
    accept(value, clear = false) {
      this.saved = value || null;
      if (clear || this.edit === value?.state) this.edit = null;
    }
    get value() { return this.edit ?? this.saved?.state ?? "unknown"; }
    get dirty() { return this.edit !== null; }
    set(value) {
      if (this.saved?.writable !== true || !ACTIVATION_STATES.includes(value)) return;
      this.edit = value === this.saved.state ? null : value;
    }
    clear() { this.edit = null; }
  }

  function resolvedField(draft, id, field, preferences = false, removing = false) {
    const row = draft.row(id);
    if (!row) return {value:null, source:"来源未提供", pending:true};
    // 选择器中的“继承”选项需要展示移除本字段后的投影；只忽略当前目标值，
    // 不修改草稿。被已保存覆盖遮蔽的上层仍只能等真实预览，不能冒称当前覆盖为继承。
    const value = removing ? null : draft.value(id, field);
    if (value) return {value, source:draft.edits.get(id) && own(draft.edits.get(id), field) ? "本层草稿" : sourceLabel(row.sources[field]), pending:false};
    // 本层覆盖被清除后，context 不含其遮蔽的上层前像；必须交给真实预览解析，不能猜宿主默认。
    if (own(row.overrides, field)) return {value:null, source:"继承值待预览", pending:true};
    if (preferences && id !== "*") {
      const source = row.sources[field];
      const ownAgentSource = draft.location.scope === "project" ? "project_agent" : "user_agent";
      const defaultEdits = draft.edits.get("*");
      if (source !== ownAgentSource && defaultEdits && own(defaultEdits, field)) {
        const next = draft.value("*", field);
        if (next) return {value:next, source:"本层通用草稿", pending:false};
        // 只有被清除的默认字段原本参与了解析，才会遮蔽下层；其他目标继续保留权威基线。
        const defaultSource = draft.location.scope === "project" ? "project_default" : "user_default";
        if (source === defaultSource) return {value:null, source:"继承值待预览", pending:true};
      }
    }
    // 原生context以inherit标记“宿主默认未观察”，它不是实际模型ID或推理档位。
    // 只有明确本层覆盖才保留字面inherit；空原生字段不能因此被能力校验误判为不兼容。
    const effective = !preferences && row.sources[field] === "host_unresolved" && row.effective[field] === "inherit" ? null : row.effective[field] ?? null;
    return {value:effective, source:sourceLabel(row.sources[field]), pending:false};
  }

  class RequestOwner {
    constructor() { this.generation = 0; this.controller = null; }
    begin() { this.controller?.abort(); this.controller = new AbortController(); return { generation: ++this.generation, signal: this.controller.signal }; }
    current(ticket) { return ticket.generation === this.generation && !ticket.signal.aborted; }
    cancel() { this.controller?.abort(); this.generation++; }
  }

  class CatalogLoader {
    constructor(api, isCurrent, onState = () => {}) {
      this.api = api; this.isCurrent = isCurrent; this.onState = onState;
      this.owner = new RequestOwner(); this.inflight = null;
    }
    current(draft) {
      // 模型来源与配置 revision 分开：保存调用偏好或启停不应让有效目录失效。
      // 缺少来源指纹时绝不冒称旧目录有效，仍由下一次显式编辑/预览自动核实。
      return draft.catalog && draft.catalogStamp && draft.catalogStamp === draft.context?.catalog_source_stamp ? draft.catalog : null;
    }
    cancel() { this.owner.cancel(); this.inflight = null; }
    load(draft, force = false) {
      // 同一范围的焦点读取、刷新按钮与预览必须等待同一个请求；不能因“正在读取”提前返回。
      // 切换范围会取消 owner，即使底层忽略 AbortSignal，晚到结果也不能回写原草稿或触发预览。
      if (this.inflight?.draft === draft && this.owner.current(this.inflight.ticket)) return this.inflight.promise;
      if (!force && this.current(draft)) return Promise.resolve(this.current(draft));
      const operation = {draft, ticket:this.owner.begin()};
      draft.catalogAttempt = draft.context?.catalog_source_stamp || draft.context?.revision;
      this.inflight = operation;
      operation.promise = this.read(operation).catch(error => {
        if (!this.owner.current(operation.ticket) || !this.isCurrent(draft)) return null;
        draft.catalogFailure = error.message;
        throw error;
      }).finally(() => {
        if (this.inflight !== operation) return;
        this.inflight = null;
        if (this.isCurrent(draft)) this.onState(draft, false);
      });
      this.onState(draft, true);
      return operation.promise;
    }
    async read({draft, ticket}) {
      const current = () => this.owner.current(ticket) && this.isCurrent(draft);
      // 目录查询可能更新宿主版本/能力，因此随后回读 context；两份来源必须一致。
      // 来源恰好变化时最多自动再读一次，持续变化则明确失败，不无限刷新或放松服务端 CAS。
      for (let attempt = 0; attempt < 2; attempt++) {
        const catalog = await this.api.catalog(draft.location, ticket.signal);
        if (!current()) return null;
        const context = await this.api.context(draft.location, ticket.signal);
        if (!current()) return null;
        draft.accept(context);
        draft.catalogAttempt = context.catalog_source_stamp || context.revision;
        if (catalog.status !== "ready") throw new ApiError("catalog_unavailable", "模型目录读取未成功，草稿已保留；请稍后再次预览。");
        if (catalog.source_stamp && catalog.source_stamp === context.catalog_source_stamp) {
          draft.catalog = catalog; draft.catalogStamp = catalog.source_stamp; draft.catalogFailure = null;
          return catalog;
        }
        draft.catalogStamp = null;
      }
      throw new ApiError("catalog_changed", "模型目录来源在读取期间持续变化，草稿已保留；请在来源稳定后再次预览。");
    }
  }

  function validCustomModelId(value) {
    // 与核心模型ID合同一致：不裁剪输入、不接受结尾换行，避免搜索词被暗改成另一配置值。
    return typeof value === "string" && value.length > 0 && value.length <= 200 &&
      /^[A-Za-z0-9]/.test(value) && !/[^A-Za-z0-9._:/+@\[\]-]/.test(value);
  }
  function modelChoices(candidates, current, inherited) {
    // 展示名与原始ID分离；目录遗漏的历史值仍是显式选项，不能被首个候选替换。
    const entries = [{value:"", label:inherited, inherited:true}];
    for (const row of candidates) entries.push({value:row.id, label:row.label || row.id});
    if (current && !entries.some(row => row.value === current)) entries.push({value:current, label:current, unknown:true});
    return entries;
  }

  // 三个上下文菜单共用展开互斥、关闭与焦点恢复规则；不接管范围切换或草稿状态。
  function bindContextMenus(contextMenus, root, closeChoices) {
    for (const menu of contextMenus) {
      menu.addEventListener("toggle", () => {
        if (!menu.open) return;
        closeChoices(); for (const other of contextMenus) if (other !== menu) other.open = false;
      });
      menu.addEventListener("keydown", event => {
        if (event.key === "Escape" && menu.open) { event.preventDefault(); menu.open = false; menu.querySelector("summary").focus(); }
      });
    }
    // 点击 label 文字时，summary 可能先 focusout 且 relatedTarget 为 null；此时隐藏
    // details 会阻断后续 label 对 radio 的原生激活。等 focusin 的落点明确后再关闭，
    // 保留菜单内的文字/控件交互，也让 Tab 或程序移到外部焦点时正常收起菜单。
    root.addEventListener("focusin", event => { for (const menu of contextMenus) if (menu.open && !menu.contains(event.target)) menu.open = false; });
    root.addEventListener("pointerdown", event => { for (const menu of contextMenus) if (menu.open && !menu.contains(event.target)) menu.open = false; });
  }

  // Node 用例直接消费同一协议、草稿和菜单监听逻辑，避免测试内另写一份生产规则。
  if (typeof module !== "undefined" && module.exports) module.exports = { rollbackNotice, ModelApi, ApiError, Draft, ActivationDraft, RequestOwner, CatalogLoader, contextContract, activationContract, applyReceiptContract, applyFailed, applyNeedsAttention, savedReadbackNotice, locationKey, preferenceContract, preferenceEmptyState, modelCandidates, effortOptions, resolvedField, validCustomModelId, modelChoices, bindContextMenus, previewNotices, invocationReasonText };
  if (typeof document === "undefined") return;

  const $ = id => document.getElementById(id);
  const embedded = document.body.dataset.transport === "mcp";
  const api = new ModelApi("", embedded ? null : undefined);
  const connection = embedded ? new globalThis.ConsoleMcpConnection.McpConnection(window) : new globalThis.ConsoleConnection.Connection(api, {
    origin:window.location.origin, cleanUrl:window.location.pathname + window.location.search,
    history:window.history, storage:() => window.sessionStorage
  });
  const validProject = globalThis.ConsoleConnection.validProject;
  if (embedded) api.mcp = connection;
  else api.connection = connection;
  const nativeDefinitions = new globalThis.ConsoleNativeDefinitions.NativeDefinitions();
  const drafts = new Map();
  const loadOwner = new RequestOwner();
  const previewOwner = new RequestOwner();
  let active = null;
  let editorMode = "dispatch_preferences";
  let section = "models";
  let switchNoticeTimer = null;
  const kindName = () => panelLabels[section] || (preferenceMode() ? "调用偏好" : "原生定义文件");
  const visibleRows = () => editorRows().filter(row => !preferenceMode() || row.role !== "*");
  const preferenceMode = () => editorMode === "dispatch_preferences";
  const editorDraft = () => preferenceMode() ? active.preferences : active;
  const editorRows = () => editorDraft().context?.roles || [];
  const editorCaps = () => editorDraft().context?.capabilities || {};
  let loading = false;
  let refreshing = false;
  let mutation = false;
  let preview = null;
  let decision = null;
  let dialogTrigger = null;
  let decisionTrigger = null;
  let connectionExpiryTimer = null;
  const catalogLoader = new CatalogLoader(api, draft => active === draft, (draft, busy) => {
    if (active !== draft) return;
    refreshing = busy;
    if (!busy) {
      // 在预览继续前同步重算真实兼容性，避免旧目录留下的 aria-invalid 抢先拒绝有效草稿。
      renderModels(); renderCapabilities(); renderActivation(); refreshFieldDisplays(); updateBatchEfforts();
    }
    setControls();
  });

  function node(tag, className, text) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (text !== undefined) result.textContent = text;
    return result;
  }
  /* 选择浮层只拥有展开、搜索和键盘活动项；原生input/select继续持有字段投影，
     FieldDraft仍是唯一草稿所有者。所有外部名称/ID仅通过node/textContent进入DOM。 */
  class ChoiceController {
    constructor() {
      this.panel = $("choice-panel"); this.list = $("choice-options"); this.search = $("choice-search"); this.current = null;
      this.popover = typeof this.panel.showPopover === "function"; this.frame = 0;
      // 不支持Popover API时移除增强属性，避免部分实现的UA隐藏规则压住同一可访问浮层。
      // 回退保留相同DOM、键盘和取消行为，不引入库或另一个选择状态机。
      if (!this.popover) this.panel.removeAttribute("popover");
      $("choice-close").addEventListener("click", () => this.close());
      $("choice-custom").addEventListener("click", () => { const value = this.customValue(); if (value) this.commit(value); });
      this.search.addEventListener("input", () => this.draw());
      this.panel.addEventListener("keydown", event => this.keydown(event));
      document.addEventListener("pointerdown", event => {
        if (this.current && !this.panel.contains(event.target) && !this.current.trigger.contains(event.target)) this.close(false);
      });
      document.addEventListener("focusin", event => {
        if (this.current && !this.panel.contains(event.target) && !this.current.trigger.contains(event.target)) this.close(false);
      });
      const reposition = () => {
        if (!this.current || this.frame) return;
        this.frame = requestAnimationFrame(() => { this.frame = 0; this.position(); });
      };
      window.addEventListener("resize", reposition); document.addEventListener("scroll", reposition, true);
      window.visualViewport?.addEventListener("resize", reposition); window.visualViewport?.addEventListener("scroll", reposition);
    }
    attach(source) {
      if (source.nextElementSibling?.dataset.pickerFor === source.id) return;
      const trigger = node("button", "picker-trigger"); trigger.type = "button"; trigger.id = source.id + "-picker";
      trigger.dataset.pickerFor = source.id; trigger.setAttribute("aria-haspopup", "dialog");
      trigger.setAttribute("aria-controls", "choice-panel"); trigger.setAttribute("aria-expanded", "false");
      trigger.append(node("span", "picker-value"), node("span", "picker-chevron")); trigger.lastChild.setAttribute("aria-hidden", "true");
      source.after(trigger); source.hidden = true;
      // label明确指向可见按钮，保留来源与错误描述；基础原生字段不再产生重复Tab停靠点。
      const label = [...source.parentElement.querySelectorAll("label"), ...document.querySelectorAll("label")].find(item => item.htmlFor === source.id);
      if (label) { trigger.dataset.label = label.textContent; label.htmlFor = trigger.id; }
      trigger.addEventListener("click", () => this.open(source, trigger));
      trigger.addEventListener("keydown", event => {
        if (["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); this.open(source, trigger, event.key === "ArrowUp"); }
      });
    }
    entries(source) {
      if (source.tagName === "SELECT") return [...source.options].filter(item => !item.disabled).map(item => ({value:item.value, label:item.textContent, inherited:item.value === ""}));
      return modelChoices(modelCandidates(active.context, currentCatalog(), preferenceMode()), source.value, source.placeholder || "沿用继承设置");
    }
    sync() {
      for (const trigger of document.querySelectorAll("[data-picker-for]")) {
        const source = $(trigger.dataset.pickerFor); if (!source) continue;
        const entry = this.entries(source).find(item => item.value === source.value);
        trigger.querySelector(".picker-value").textContent = entry?.label || source.value || "请选择";
        trigger.disabled = source.disabled; trigger.setAttribute("aria-invalid", source.getAttribute("aria-invalid") || "false");
        trigger.setAttribute("aria-label", (source.getAttribute("aria-label") || trigger.dataset.label || "选择") + "：" + trigger.textContent);
        trigger.setAttribute("aria-describedby", source.getAttribute("aria-describedby") || "");
      }
      if (!this.current) return;
      const source = $(this.current.source.id), trigger = source && $(source.id + "-picker");
      // 目录回读会重绘字段；只在同一上下文、同一opaque身份/字段上移交短暂浮层归属。
      // 身份变更或导航必须关闭，不能把旧搜索确认到新的同名行。
      if (!source || !trigger || trigger.disabled || this.current.context !== locationKey(active.location) + editorMode ||
          source.dataset.agent !== this.current.agent) { this.close(false); return; }
      this.current.source = source; this.current.trigger = trigger; trigger.setAttribute("aria-expanded", "true"); this.draw();
    }
    open(source, trigger, last = false) {
      if (trigger.disabled) return;
      if (this.current?.source === source) { this.close(); return; }
      this.close(false); closeContextMenus();
      const model = source.tagName === "INPUT";
      this.current = {source, trigger, model, agent:source.dataset.agent, context:locationKey(active.location) + editorMode, index:0};
      $("choice-title").textContent = model ? "选择模型" : source.id === "activation-state" ? "本层工作流设置" : "选择推理强度";
      $("choice-search-area").hidden = !model; this.list.tabIndex = model ? -1 : 0;
      this.list.setAttribute("aria-label", $("choice-title").textContent); this.search.value = "";
      this.search.setAttribute("aria-expanded", String(model)); trigger.setAttribute("aria-expanded", "true");
      this.panel.hidden = false; if (this.popover) this.panel.showPopover();
      this.draw(); if (last) this.activate(this.list.children.length - 1);
      (model ? this.search : this.list).focus({preventScroll:true}); this.position();
      // 确认展开意图后才按需读取目录。若在pointerdown产生的focus中立即回读，
      // 表格高度可能在pointerup前改变，导致原按钮收不到click；展开后回读由同一浮层接管。
      if (model) ensureCatalog();
    }
    customAllowed() {
      // 提交入口与帮助文字共用同一能力判断：alias/tier偏好不接受完整模型ID，
      // 原生定义和model_id偏好仍保留原有自定义能力，不从搜索文本推断平台权限。
      return Boolean(this.current?.model && (!preferenceMode() || editorCaps().model_format === "model_id"));
    }
    customValue() {
      const source = this.current?.source, value = this.search.value;
      return this.customAllowed() && validCustomModelId(value) && !this.entries(source).some(row => row.value === value) ? value : "";
    }
    draw() {
      if (!this.current) return;
      const {source, model} = this.current, query = model ? this.search.value.trim().toLocaleLowerCase() : "";
      const entries = this.entries(source).filter(row => !query || (row.label + " " + row.value).toLocaleLowerCase().includes(query));
      this.list.replaceChildren();
      entries.forEach((entry, index) => {
        const option = node("div", "choice-option"); option.id = "choice-option-" + index; option.dataset.value = entry.value;
        option.setAttribute("role", "option"); option.setAttribute("aria-selected", String(entry.value === source.value));
        option.dataset.inherited = String(entry.inherited === true);
        const check = node("span", "option-check", entry.value === source.value ? "✓" : ""); check.setAttribute("aria-hidden", "true");
        const copy = node("span", "option-copy"); copy.append(node("strong", "", entry.label));
        if (model && entry.value) copy.append(node("small", "", entry.value)); option.append(check, copy);
        const badge = entry.unknown ? "目录未列出" : entry.inherited ? "继承" : entry.value === source.value ? "当前" : "";
        if (badge) option.append(node("span", "option-badge", badge));
        option.addEventListener("pointermove", () => this.activate(index, false));
        option.addEventListener("pointerdown", event => event.preventDefault());
        option.addEventListener("click", () => this.commit(entry.value)); this.list.append(option);
      });
      $("choice-empty").hidden = entries.length > 0;
      const custom = this.customValue(); $("choice-custom").hidden = !custom;
      $("choice-custom").textContent = custom ? "＋ 使用自定义 ID：" + custom : "使用自定义模型 ID";
      // 非法模型ID仍可作为搜索词，但不能形成自定义提交；说明准确指出修正方法。
      // 受限平台直接说明alias/tier合同，避免展示一个实际上不可用的泛化自定义承诺。
      const invalidCustomInput = model && this.customAllowed() && this.search.value && !validCustomModelId(this.search.value);
      $("choice-help").textContent = invalidCustomInput ?
        "仅用于搜索：自定义 ID 须以英文字母/数字开头，最多200位，仅含字母、数字及 . _ : / + @ [ ] -" :
        !model ? "↑ ↓ / Home End 选择 · Enter 确认 · Esc 取消" :
        this.customAllowed() ? "↑ ↓ 选择 · Enter 确认 · Esc 取消 · 自定义值的模型能力待核实" :
        active.location.host === "antigravity" ? "仅使用子代理 flash / pro tier · 会话模型 ID 不适用" :
        "调用偏好仅接受官方别名 · 完整 ID 请在原生定义编辑";
      this.activate(Math.max(0, entries.findIndex(row => row.value === source.value)), false); this.position();
    }
    activate(index, scroll = true) {
      if (!this.current) return;
      const rows = [...this.list.children]; this.current.index = rows.length ? Math.max(0, Math.min(index, rows.length - 1)) : -1;
      rows.forEach((row, i) => { row.dataset.active = String(i === this.current.index); });
      const receiver = this.current.model ? this.search : this.list, option = rows[this.current.index];
      if (option) { receiver.setAttribute("aria-activedescendant", option.id); if (scroll) option.scrollIntoView({block:"nearest"}); }
      else receiver.removeAttribute("aria-activedescendant");
    }
    commit(value) {
      if (!this.current) return;
      const {source, trigger} = this.current;
      // 搜索、方向键、取消绝不触发配置事件；确认才经过原字段既有事件更新唯一Draft。
      this.close(false); source.value = value;
      source.dispatchEvent(new Event(source.tagName === "INPUT" ? "input" : "change", {bubbles:true}));
      this.sync(); if (trigger.isConnected && !trigger.disabled) trigger.focus();
    }
    close(returnFocus = true) {
      if (!this.current) return;
      const trigger = this.current.trigger; this.current = null;
      if (this.popover && this.panel.matches(":popover-open")) this.panel.hidePopover();
      this.panel.hidden = true; trigger.setAttribute("aria-expanded", "false");
      this.search.setAttribute("aria-expanded", "false"); this.search.removeAttribute("aria-activedescendant"); this.list.removeAttribute("aria-activedescendant");
      if (returnFocus && trigger.isConnected && !trigger.disabled) trigger.focus();
    }
    position() {
      if (!this.current) return;
      const rect = this.current.trigger.getBoundingClientRect(), viewport = window.visualViewport;
      const left = (viewport?.offsetLeft || 0) + 8, top = (viewport?.offsetTop || 0) + 8;
      const width = viewport?.width || document.documentElement.clientWidth, height = viewport?.height || window.innerHeight;
      // 视觉视口同时覆盖缩放和软键盘；表格不裁切浮层，过长候选仅在自身滚动。
      this.panel.style.width = Math.min(Math.max(rect.width, this.current.model ? 360 : 280), width - 16) + "px";
      this.panel.style.maxHeight = Math.max(40, Math.min(440, height - 16)) + "px";
      const above = rect.top - top - 6, below = top + height - 16 - rect.bottom - 6;
      const upwards = below < Math.min(this.panel.scrollHeight, 240) && above > below;
      this.panel.style.maxHeight = Math.max(40, Math.min(440, upwards ? above : below, height - 16)) + "px";
      const box = this.panel.getBoundingClientRect();
      this.panel.style.left = Math.max(left, Math.min(rect.left, left + width - 16 - box.width)) + "px";
      this.panel.style.top = Math.max(top, Math.min(upwards ? rect.top - box.height - 6 : rect.bottom + 6, top + height - 16 - box.height)) + "px";
    }
    keydown(event) {
      if (!this.current || event.isComposing) return;
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); this.close(); return; }
      if (event.key === "Tab") {
        const local = [...this.panel.querySelectorAll("button,input,[tabindex='0']")].filter(item => !item.disabled && item.tabIndex >= 0 && item.getClientRects().length);
        const next = local[local.indexOf(document.activeElement) + (event.shiftKey ? -1 : 1)]; event.preventDefault();
        if (next) next.focus();
        else {
          const trigger = this.current.trigger;
          const targets = [...document.querySelectorAll("a[href],button,input,select,summary,[tabindex='0']")].filter(item => !this.panel.contains(item) && !item.disabled && item.tabIndex >= 0 && item.getClientRects().length);
          const target = targets[targets.indexOf(trigger) + (event.shiftKey ? -1 : 1)]; this.close(false); (target || trigger).focus();
        }
        return;
      }
      if (![this.search, this.list].includes(event.target)) return;
      const count = this.list.children.length;
      if (["ArrowDown", "ArrowUp"].includes(event.key) || event.target === this.list && ["Home", "End"].includes(event.key)) {
        event.preventDefault(); this.activate(event.key === "Home" ? 0 : event.key === "End" ? count - 1 : count ? (this.current.index + (event.key === "ArrowDown" ? 1 : -1) + count) % count : -1);
      } else if (event.key === "Enter" || event.key === " " && event.target === this.list) {
        event.preventDefault(); const option = this.list.children[this.current.index];
        if (option) this.commit(option.dataset.value); else if (this.customValue()) this.commit(this.customValue());
      }
    }
  }
  const choices = new ChoiceController();

  function message(text, tone = "info", target = $("feedback")) {
    target.textContent = text; target.dataset.tone = tone; target.hidden = !text;
  }
  function describeLocation(location) {
    return HOST_LABELS[location.host] + " · " + (location.scope === "global" ? "用户级" : "项目 " + location.project);
  }
  function followLabel() { return "清除字段（恢复宿主默认）"; }
  function writable(row) { return row.writable === true; }
  function readOnlyReason(row) {
    // 权限与来源仅展示服务端明确提供的字段；插件 ID 或文件路径都不能替代可写判定。
    const known = {"Plugin assets are read-only; no official per-agent override is assumed.":"插件缓存只读。请切换到调用偏好，为通用默认或此调用身份设置模型。", "Select the definition's own scope before editing its native file.":"此定义属于其他范围；切换到其用户级或项目范围后编辑原生文件。", "The native definition has no owner write permission.":"原生文件没有属主写权限；请核对文件权限，或使用独立调用偏好。"};
    return typeof row.read_only_reason === "string" ? known[row.read_only_reason] || row.read_only_reason :
      typeof row.writable_reason === "string" ? row.writable_reason : row.writable === false ? "此 Agent 不允许在当前范围写入。" : "服务端未提供写入权限，暂不可编辑。";
  }
  function effectiveDraftModel(id) {
    return resolvedField(editorDraft(), id, "model", preferenceMode()).value;
  }
  function currentCatalog() {
    return catalogLoader.current(active);
  }
  function fillEfforts(select, current, model) {
    select.replaceChildren();
    const result = effortOptions(active.context, currentCatalog(), model, preferenceMode());
    const entries = [["", preferenceMode() ? "清除本层字段（继承上层）" : followLabel()], ...result.values.map(value => [value, value + (result.verified ? "" : "（能力未核实）")])];
    if (current && !result.values.includes(current)) entries.push([current, current + "（已有值不受当前目录支持，请重选或清除）"]);
    for (const [value, label] of entries) { const option = node("option", "", label); option.value = value; select.append(option); }
    select.value = current ?? "";
    return result;
  }
  function updateBatchEfforts() {
    const ids = [...editorDraft().selected];
    const models = new Set(ids.map(id => $("batch-model-enabled").checked ? $("batch-model").value || null : effectiveDraftModel(id)));
    const mixed = models.size > 1;
    fillEfforts($("batch-effort"), $("batch-effort").value || "", mixed ? null : [...models][0]);
    // 多模型只允许共有档位的交集；每个模型的未知合同值也不能变成已验证能力。
    if (mixed) {
      const sets = [...models].map(model => effortOptions(active.context, currentCatalog(), model, preferenceMode()).values);
      const shared = sets[0]?.filter(value => sets.every(values => values.includes(value))) || [];
      for (const option of [...$("batch-effort").options]) if (option.value && !shared.includes(option.value)) option.remove();
    }
    $("batch-effort-help").textContent = mixed ? "所选模型不同，只提供共有推理档位。" : "";
  }
  function renderModels() {
    const values = new Map(modelCandidates(active.context, currentCatalog(), preferenceMode()).map(row => [row.id, row.label || row.id]));
    if (!preferenceMode()) values.set("inherit", "直接跟随宿主");
    const options = $("model-options"); options.replaceChildren();
    for (const [value, label] of values) { const option = node("option", "", label); option.value = value; options.append(option); }
  }
  function renderCapabilities() {
    const caps = editorCaps();
    $("capability-status").textContent = !preferenceMode() ? "" : caps.model_format === "alias" ?
      "Claude 调用偏好使用别名，完整模型 ID 用于原生定义。" : caps.model_format === "tier" ?
        "Antigravity 子代理使用 inherit、flash 或 pro。" : "";
    $("capability-status").hidden = !$("capability-status").textContent;
    const catalog = currentCatalog();
    $("catalog-status").textContent = active.catalogFailure || (catalog ? "本范围模型目录已读取 · " + catalog.models.length + " 项；候选可见不证明账户可调用。" : active.catalog ? "上下文已变化，旧目录已失效；开始编辑时重新读取。" : "开始编辑时按需读取本机目录，也可显式刷新。");
    const list = $("catalog-sources"); list.replaceChildren();
    const sources = {documented_parameter_contract:"工具参数合同（本机映射尚未读取）", official_model_list:"本机 Codex model/list", explicit_official_catalog:"本机明确配置的模型目录", official_alias_local_mapping:"本机 Claude 别名映射", user_model_picker:"本机用户模型菜单", current_local_configuration:"本机当前模型配置", saved_native_definition_unverified:"已保存原生定义（可调用性未验证）", official_subagents_tier:"官方子代理 tier 合同"};
    for (const row of modelCandidates(active.context, catalog, preferenceMode())) list.append(node("li", "", (row.label || row.id) + " · " + (sources[row.source] || row.source)));
    for (const note of catalog?.notes || []) list.append(node("li", "", note));
  }
  function renderDiagnostics() {
    const diagnostics = Array.isArray(active.context?.diagnostics) ? active.context.diagnostics : [];
    const incomplete = active.context?.inventory_complete === false;
    $("discovery-diagnostics").hidden = !diagnostics.length && !incomplete;
    $("discovery-summary").textContent = (incomplete ? "发现不完整" : "发现诊断") + " · " + diagnostics.length + " 项";
    $("discovery-completeness").textContent = incomplete ? "部分定义或来源无法安全解析。已解析且可写的定义仍可编辑；当前清单与命名调用结果不能视为完整。" : "以下为本次原生文件发现的说明；磁盘清单不等于当前会话已加载。";
    const list = $("discovery-items"); list.replaceChildren();
    for (const item of diagnostics) {
      if (!object(item)) continue;
      const code = typeof item.code === "string" ? item.code : "未提供诊断代码";
      const explanation = typeof item.message === "string" ? item.message : ({codex_plugin_agents_not_supported:"Codex 插件不提供可写原生 Agent；请使用上方调用偏好。", plugin_agent_read_only:"插件缓存定义只读；请使用调用偏好。", native_parse_failed:"原生定义解析失败；请核对该文件格式后重新读取。"}[code] || "此来源的原生定义未能完整确认；可先使用调用偏好，检查来源后重新读取。");
      list.append(node("li", "", explanation + "（" + code + "）" + (typeof item.source === "string" && item.source ? " · " + item.source : "")));
    }
  }
  function renderActivationRecovery(target, value) {
    target.replaceChildren();
    if (!value) { target.append(node("p", "help", "恢复信息尚未读取。")); return; }
    target.append(node("p", "help", "独立配置组件重新打开命令（请自行在终端执行）："));
    target.append(node("code", "recovery-command", value.recovery.open_command || "服务未提供重新打开命令"));
    const steps = node("ol", "help");
    for (const step of value.recovery.official_steps) steps.append(node("li", "", step));
    target.append(steps);
    // 仅展示官方 HTTP(S) 资料链接，服务数据不能提供 javascript: 等可执行导航。
    try {
      const url = new URL(value.recovery.documentation_url);
      if (["https:", "http:"].includes(url.protocol)) {
        const link = node("a", "", "查看平台官方管理说明"); link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer"; target.append(link);
      }
    } catch (_) { /* 未提供有效官方链接时保留文字步骤，不生成猜测链接。 */ }
  }
  function renderActivation() {
    const value = active.activation.saved;
    $("activation-card").setAttribute("aria-busy", String(loading));
    $("activation-scope").textContent = describeLocation(active.location) + (active.location.scope === "global" ? " · 用户级默认" : active.location.host === "claude" ? " · 仅本机当前项目（local）" : " · 当前项目覆盖");
    const facts = $("activation-saved"); facts.replaceChildren();
    for (const [label, text] of [["已保存本层值", activationLabel(value?.state)], ["继承值", activationLabel(value?.inherited_state)],
      ["继承来源", value?.inherited_source || "未知／未观察到"], ["已观察配置结果", activationLabel(value?.effective_state)],
      ["插件身份", value?.plugin_id || "未知"], ["目标配置路径", value?.source_path || "未确定"]]) {
      const fact = node("div"); fact.append(node("dt", "", label), node("dd", "", text)); facts.append(fact);
    }
    $("activation-state").value = ACTIVATION_STATES.includes(active.activation.value) ? active.activation.value : "";
    $("activation-readonly").textContent = !value ? "工作流状态尚未读取，暂不可编辑。" : value.supported === false ? "当前平台不支持此启停设置。" + (value.read_only_reason || "") : value.writable !== true ? value.read_only_reason || "当前来源无法安全写入。" : "";
    $("activation-readonly").hidden = !$("activation-readonly").textContent;
    const diagnostics = $("activation-diagnostics"); diagnostics.replaceChildren();
    for (const item of value?.diagnostics || []) diagnostics.append(node("li", "", item.message + "（" + item.code + "）"));
    diagnostics.hidden = !diagnostics.childElementCount;
    renderActivationRecovery($("activation-recovery"), value);
  }
  function setControls() {
    const available = connection.ready && Boolean(active.context) && !loading && !mutation;
    const editable = available && editorRows().some(writable);
    const invalid = editorDraft().unavailableEdits.length > 0;
    const activation = section === "activation";
    const current = activation ? active.activation : editorDraft();
    $("activation-state").disabled = !available || active.activation.saved?.writable !== true;
    $("role-list").setAttribute("aria-busy", String(loading));
    for (const control of document.querySelectorAll("[data-host], [data-section], input[name=scope], #open-native, #back-preferences")) control.disabled = mutation;
    if (embedded) document.querySelector("input[name=scope][value=project]").disabled = mutation || !connection.knownProject;
    $("load-project").disabled = mutation;
    $("reload-context").disabled = mutation || loading;
    $("refresh-catalog").disabled = !available || refreshing;
    $("refresh-catalog").textContent = refreshing ? "正在刷新…" : "刷新目录";
    $("refresh-native").disabled = !connection.ready || loading || mutation;
    for (const button of document.querySelectorAll("[data-definition]")) button.disabled = mutation || loading;
    $("preview-changes").disabled = !available || !current.dirty || active.conflicted || (activation ? active.activation.saved?.writable !== true : invalid);
    $("preview-changes").textContent = mutation && !$("preview-dialog").open ? "正在预览…" : "预览并保存";
    $("discard-draft").disabled = !current.dirty || mutation;
    $("reset-platform").disabled = !editable || !editorRows().some(row => FIELDS.some(field => editorDraft().value(row.role, field)));
    $("reset-platform").textContent = preferenceMode() ? "清除本范围调用偏好" : "清除本范围原生字段";
    $("batch-model").disabled = !editable || !$("batch-model-enabled").checked;
    $("batch-effort-enabled").disabled = !editable || editorCaps().effort === false;
    $("batch-effort").disabled = !editable || !$("batch-effort-enabled").checked || editorCaps().effort === false;
    $("batch-model-enabled").disabled = !editable;
    $("apply-batch").disabled = !editable || !editorDraft().selected.size || (!$("batch-model-enabled").checked && !$("batch-effort-enabled").checked);
    const selectable = visibleRows().filter(writable);
    $("select-all").disabled = !available || !selectable.length;
    $("select-all").checked = selectable.length > 0 && selectable.every(row => editorDraft().selected.has(row.role));
    $("select-all").indeterminate = selectable.some(row => editorDraft().selected.has(row.role)) && !$("select-all").checked;
    $("batch-summary").textContent = "已选 " + editorDraft().selected.size + " 个 Agent";
    $("draft-status").textContent = current.dirty ? (activation ? "1 项未保存更改" : editorDraft().count + " 项未保存更改") : "无未保存更改";
    if (!activation && invalid) $("draft-status").textContent += " · 有身份已消失或变为只读，请先放弃草稿";
    if (active.conflicted) $("draft-status").textContent += " · 需重新读取";
    $("recovery-context").hidden = !active.conflicted && !(embedded && connection.ready && !active.context && !loading);
    $("recovery-context").disabled = mutation || loading;
    $("view-receipt").hidden = !active.receipt;
    $("view-receipt").disabled = mutation;
    $("draft-context").textContent = describeLocation(active.location) + " · " + kindName();
    $("save-bar").dataset.dirty = String(current.dirty);
    $("save-bar").hidden = !["models", "activation"].includes(section);
    $("nav-models").dataset.dirty = active.preferences.count ? String(active.preferences.count) : "";
    $("nav-native").dataset.dirty = active.count ? String(active.count) : "";
    $("nav-activation").dataset.dirty = active.activation.dirty ? "1" : "";
    for (const control of document.querySelectorAll("#agent-rows input, #agent-rows select, #default-settings input, #default-settings select, #native-detail input, #native-detail select, [data-reset]")) {
      const row = editorDraft().row(control.dataset.agent);
      control.disabled = !available || !row || !writable(row) || (control.dataset.field === "effort" && editorCaps().effort === false && !editorDraft().value(row.role, "effort")) ||
        (control.dataset.reset !== undefined && !FIELDS.some(field => editorDraft().value(row.role, field)));
    }
    choices.sync();
  }
  function rowState(row, target) {
    const draft = editorDraft();
    const dirty = draft.edits.has(row.role);
    target.replaceChildren();
    const status = node("span", "row-state", dirty ? "未保存草稿" : FIELDS.some(field => row.overrides[field]) ? "已配置" : "继承");
    status.dataset.dirty = String(dirty); target.append(status);
    if (dirty) target.append(node("p", "row-hint", "已保存 · " + FIELDS.map(field => row.overrides[field] || "继承").join(" / ")));

    const reset = node("button", "text-button sg-quiet row-reset", preferenceMode() ? "恢复继承" : "清除字段"); reset.type = "button";
    reset.dataset.agent = row.role; reset.dataset.reset = "true"; reset.setAttribute("aria-label", (row.role === "*" ? "通用默认" : row.name || row.role) + " · " + reset.textContent);
    reset.addEventListener("click", () => {
      for (const field of FIELDS) draft.set(row.role, field, null);
      render(); message("已更新当前目标草稿；预览保存后才记录。");
      // 重绘后回到同一真实身份的模型字段；不拼接opaque ID为选择器，避免特殊字符改变匹配。
      [...document.querySelectorAll("[data-field='model']")].find(control => control.dataset.agent === row.role)?.nextElementSibling?.focus();
    });
    if (row.role === "*") {
      // 默认状态说明与恢复操作组成同一可换行组；6px间隔由共享CSS控制，绝不推到行尾。
      const group = node("div", "default-state-actions"); group.append(status, reset);
      target.prepend(node("span", "state-label", "当前层"), group);
    } else target.append(reset);
    if (!preferenceMode() && row.dispatch_ready === false) {
      target.append(node("p", "blocked-reason", "派发受阻：" + (invocationReasonText(row.blocked_reason) || "当前调用能力未确认")));
    }
    if (object(row.per_invocation) && row.per_invocation.ready === false) target.append(node("p", "row-hint", "单次调用覆盖受阻；原生文件可写性独立判断。"));
  }
  function fieldControl(row, field, index) {
    const container = node("div", "field-cell");
    const id = "agent-" + index + "-" + field;
    const label = node("label", row.role === "*" ? "field-label" : "cell-label", FIELD_LABELS[field]); label.htmlFor = id; container.append(label);
    const input = node(field === "model" ? "input" : "select"); input.id = id; input.dataset.agent = row.role; input.dataset.field = field;
    const displayName = row.role === "*" ? "通用默认" : row.name || row.role;
    input.setAttribute("aria-label", displayName + " 的" + FIELD_LABELS[field] + "（" + row.role + "）");
    input.setAttribute("aria-describedby", id + "-hint " + id + "-error");
    input.addEventListener("focus", ensureCatalog);
    if (field === "model") {
      // 原生 input+datalist 保留任意已保存ID与目录为空时的输入能力；绝不以第一候选替换历史值。
      input.type = "text"; input.maxLength = 200; input.spellcheck = false; input.autocomplete = "off"; input.setAttribute("list", "model-options");
      input.value = editorDraft().value(row.role, field) ?? "";
    }
    container.append(input);
    const hint = node("p", "row-hint"); hint.id = id + "-hint"; container.append(hint);
    const error = node("p", "row-error"); error.id = id + "-error"; error.hidden = true; container.append(error);
    input.addEventListener(field === "model" ? "input" : "change", () => {
      editorDraft().set(row.role, field, input.value || null);
      // 只刷新推导的候选、来源和状态；不重建正编辑的input，避免丢失光标和输入法组合。
      refreshFieldDisplays(); updateBatchEfforts(); setControls();
    });
    choices.attach(input);
    return container;
  }
  function refreshFieldDisplays() {
    for (const root of document.querySelectorAll("[data-row]")) {
      const row = editorDraft().row(root.dataset.row); if (!row) continue;
      root.classList.toggle("is-dirty", editorDraft().edits.has(row.role));
      for (const field of FIELDS) {
        const input = root.querySelector('[data-field="' + field + '"]');
        const resolved = resolvedField(editorDraft(), row.role, field, preferenceMode());
        const inherited = resolvedField(editorDraft(), row.role, field, preferenceMode(), true);
        const current = editorDraft().value(row.role, field);
        const hint = $(input.id + "-hint"), error = $(input.id + "-error");
        const forecast = resolved.pending ? "预计值待预览" :
          "预计 " + (resolved.value || "宿主默认") + (resolved.source === "宿主默认" ? "" : " · " + resolved.source);
        if (field === "model") {
          input.placeholder = inherited.pending ? "继承值待预览" : (inherited.value || "宿主默认") + " · 继承";
          const known = modelCandidates(active.context, currentCatalog(), preferenceMode()).some(item => item.id === current);
          hint.textContent = forecast + (current && !known ? " · 当前值未列出，原值保留" : "") + (!current ? " · 留空继承" : "");
        } else {
          const options = fillEfforts(input, current, effectiveDraftModel(row.role));
          input.options[0].textContent = editorCaps().effort === false ? "不支持独立推理" : inherited.pending ? "继承值待预览" : (inherited.value || "宿主默认") + " · 继承";
          const effectiveEffort = current || (!resolved.pending ? resolved.value : null);
          const incompatible = Boolean(effectiveEffort && (editorCaps().effort === false || options.verified && !options.values.includes(effectiveEffort)));
          error.textContent = incompatible ? "已有推理值与当前模型不兼容；请重选或清除。原值已保留。" : "";
          error.hidden = !incompatible; input.setAttribute("aria-invalid", String(incompatible));
          hint.textContent = editorCaps().effort === false ? "当前平台不支持独立推理；已有值可显式清除" : forecast + (!options.verified ? " · 模型能力未核实" : "");
        }
      }
      const modelHint = $(root.querySelector('[data-field="model"]').id + "-hint");
      const effortHint = $(root.querySelector('[data-field="effort"]').id + "-hint");
      effortHint.classList.toggle("sr-only", modelHint.textContent === effortHint.textContent);
      rowState(row, root.querySelector(".state-cell"));
    }
  }
  function renderRows() {
    const body = $("agent-rows"); body.replaceChildren(); $("default-settings").replaceChildren();
    const rows = visibleRows();
    if (preferenceMode()) $("native-detail").replaceChildren();
    if (!preferenceMode()) { delete $("default-settings").dataset.row; renderNative(); return; }
    const defaultRow = preferenceMode() ? editorDraft().row("*") : null;
    $("default-settings").hidden = !defaultRow;
    if (defaultRow) {
      const root = $("default-settings"); root.dataset.row = "*";
      const name = node("div", "default-name"); name.append(node("h3", "", "通用默认"), node("p", "help", "未设置的 Agent 按来源继承"));
      const state = node("div", "state-cell default-status");
      root.append(name, fieldControl(defaultRow, "model", "default"), fieldControl(defaultRow, "effort", "default"), state);
    } else delete $("default-settings").dataset.row;
    $("agent-count").textContent = String(rows.length);
    $("agent-table").hidden = !rows.length;
    $("batch-toggle").hidden = !rows.some(writable);
    if (!rows.some(writable)) { $("batch-panel").hidden = true; $("batch-toggle").setAttribute("aria-expanded", "false"); }
    $("empty-state").hidden = rows.length > 0;
    $("empty-state").textContent = preferenceEmptyState(active.context, loading, embedded);
    rows.forEach((row, index) => {
      const tr = node("tr"); tr.dataset.row = row.role;
      const identity = node("th"); identity.scope = "row";
      const label = node("label", "identity-label"); const checkbox = node("input"); checkbox.type = "checkbox"; checkbox.dataset.agent = row.role;
      checkbox.setAttribute("aria-label", "选择 " + row.role); checkbox.checked = editorDraft().selected.has(row.role);
      checkbox.addEventListener("change", () => { checkbox.checked ? editorDraft().selected.add(row.role) : editorDraft().selected.delete(row.role); updateBatchEfforts(); setControls(); });
      label.append(checkbox,node("strong", "", preferenceMode() ? row.role : row.name || row.role)); identity.append(label);
      identity.append(node("p", "row-hint", sourceLabel(row.origin) + " · " + (writable(row) ? "可编辑" : "只读") + (preferenceMode() && !row.discovered ? " · 历史身份未发现" : "")));
      const details = node("details", "row-details"); details.append(node("summary", "", "身份与来源详情"));
      for (const [caption,value] of [["稳定身份",row.role],["调用名",row.invoke_name],["原生名称",row.native_name],["文件",row.source_path],["范围",sourceLabel(row.scope || active.location.scope)],["定义状态",DEFINITION_LABELS[row.definition_status] || row.definition_status],["遮蔽来源",row.shadowed_by]]) if (value) details.append(node("p", "", caption + "：" + value));
      if (!writable(row)) details.append(node("p", "", readOnlyReason(row)));
      if (row.per_invocation?.blocked_reason) details.append(node("p", "", "单次调用覆盖：" + invocationReasonText(row.per_invocation.blocked_reason)));
      identity.append(details); tr.append(identity);
      for (const field of FIELDS) { const td = node("td"); td.append(fieldControl(row, field, index)); tr.append(td); }
      const state = node("td", "state-cell"); tr.append(state); body.append(tr);
    });
    refreshFieldDisplays();
  }
  function renderNative() {
    const key = locationKey(active.location), rows = active.context?.roles || [];
    const projection = nativeDefinitions.project(key, rows);
    const list = $("native-items"); list.replaceChildren();
    $("native-search").value = projection.query;
    $("native-search-status").textContent = loading ? "正在读取原生定义…" : rows.length ? projection.rows.length + " / " + rows.length + " 个定义" : "";
    for (const row of projection.rows) {
      const button = node("button", "definition-item sg-quiet"); button.type = "button"; button.dataset.definition = row.role;
      button.setAttribute("aria-pressed", String(projection.selected?.role === row.role));
      // 左侧只承担按名称选择的导航职责；来源、路径、权限与职责仍在右侧详情显示。
      // 搜索继续使用完整真实行，不删搜索字段，也不把长描述重复塞进可访问名称。
      button.append(node("strong", "", row.name || row.role));
      button.addEventListener("click", () => {
        choices.close(false); nativeDefinitions.select(key, row.role, rows); renderNative(); setControls();
        [...list.querySelectorAll("[data-definition]")].find(item => item.dataset.definition === row.role)?.focus();
      });
      list.append(button);
    }
    if (!projection.rows.length) list.append(node("p", "help", rows.length ? "没有匹配的定义；当前选中项与草稿保持。" : loading ? "正在读取…" : "当前发现范围没有自定义定义。"));
    const detail = $("native-detail"); detail.replaceChildren();
    const row = projection.selected;
    if (!row) {
      detail.append(node("h3", "", rows.length ? "先前选择的定义已不可用" : "尚未发现自定义原生定义"), node("p", "help",
        rows.length ? "请明确选择清单中的真实定义；已有草稿不会迁移到同名来源。" : active.location.host === "codex" ?
          "此清单只显示磁盘中实际发现的原生定义。请从 Codex 的 xy-config 入口重新打开，以自动补齐缺失的内置定义；项目范围可继承用户级定义。仍可通过调用偏好编辑通用默认。" :
          "此清单来自当前用户、项目与宿主可发现的插件来源；可重新读取或载入定义所属项目。"));
      return;
    }
    const title = node("header", "definition-title");
    const copy = node("div"); copy.append(node("h3", "", row.name || row.role), node("p", "help", row.invoke_name || row.native_name || row.role));
    title.append(copy, node("span", "row-state", writable(row) ? "可编辑" : "只读")); detail.append(title);
    const source = node("section", "definition-source sg-card"); source.append(node("h4", "", "定义来源"), node("p", "", sourceLabel(row.origin)),
      node("code", "location", row.source_path || "宿主未提供来源路径"));
    if (!writable(row)) source.append(node("p", "help", readOnlyReason(row)));
    detail.append(source);
    const fields = node("div", "definition-edit-fields"); fields.dataset.row = row.role;
    fields.append(fieldControl(row, "model", "native"), fieldControl(row, "effort", "native"), node("div", "state-cell"));
    detail.append(fields);
    const facts = node("dl", "definition-facts");
    for (const [label, value] of globalThis.ConsoleNativeDefinitions.facts(row)) {
      const item = node("div"); item.append(node("dt", "", label), node("dd", "", label === "定义状态" ? DEFINITION_LABELS[value] || value : value)); facts.append(item);
    }
    detail.append(facts, node("h4", "", "职责摘要"), node("p", "definition-description", row.description || "宿主未提供职责说明。"));
    refreshFieldDisplays();
  }
  const panelLabels = {tasks:"任务与 QA", versions:"版本管理", diagnostics:"诊断与帮助", activation:"工作流启停"};
  const qaKinds = {batch:"分批 QA", final:"综合验收", light:"轻量检查"};
  const stateNames = {DECLARED:"已声明", READY:"待领取", RUNNING:"执行中", BUILD_VERIFIED:"自查通过",
    QA_PENDING:"待验收", QA_RUNNING:"验收中", QA_PASSED:"验收通过", QA_FAILED:"验收未通过",
    BLOCKED:"受阻", DONE:"已完成", FAILED:"失败", CANCELLED:"已取消", PASS:"通过", FAIL:"未通过"};
  const panelOwner = new RequestOwner();
  let panelKey = null, rows = [], rollback = null;

  function facts(items, compact = false) {
    const dl = node("dl", compact ? "activation-facts" : "pool-fields");
    for (const [name, value] of items) {
      const group = compact ? node("div") : dl;
      group.append(node("dt", "", name), node("dd", "", value ?? "未知"));
      if (compact) dl.append(group);
    }
    return dl;
  }
  function detail(label, caption, status, items) {
    const el = node("details", "pool-detail"), title = node("summary");
    title.append(node("strong", "", label), node("span", "", caption), node("span", "row-state", status));
    el.append(title, facts(items));
    return el;
  }
  function filterTasks() {
    const query = $("task-query").value.trim().toLowerCase(), category = $("task-kind").value, state = $("task-state").value;
    const visible = rows.filter(({row, qa}) => (!state || row.state === state)
      && (category === "all" || (qa ? category === "qa" || category === row.kind : category === "task"))
      && [row.pm, row.role, row.request_id, row.task_id, ...(qa ? row.scope : [])].join(" ").toLowerCase().includes(query));
    $("task-count").textContent = rows.length ? (visible.length ? "显示 " + visible.length + " / " + rows.length + " 条" : "暂无匹配，请调整筛选条件。") : "";
    $("task-results").replaceChildren(...visible.map(({row, qa}) => {
      const fields = [["请求", row.request_id], ["主会话", row.pm], ["原始状态", row.state]];
      if (qa) fields.push(["覆盖任务", row.scope.join("、") || "未提供"], ["验收回执数", row.evidence], ["退回记录数", row.rework]);
      else fields.push(["执行名额", row.execution], ["保护路径", row.paths], ["语义锁", row.locks],
        ["阻塞原因", row.blocker || "无"], ["下一步", row.next_action || "未提供"]);
      return detail(row.task_id, qa ? qaKinds[row.kind] || "QA" : row.role, stateNames[row.state] || row.state, fields);
    }));
  }
  function showTasks(data) {
    if (!["empty","ok","blocked","unavailable"].includes(data.status) || !Array.isArray(data.tasks) ||
        !Array.isArray(data.qa) || !Array.isArray(data.blockers) || data.qa.some(row => !Array.isArray(row.scope))) {
      throw new ApiError("invalid_response", "任务快照格式无效，请刷新。");
    }
    $("task-status").textContent = data.message;
    const summary = $("task-summary");
    rows = [...data.tasks.map(row => ({row, qa:false})), ...data.qa.map(row => ({row, qa:true}))];
    if (["empty", "ok"].includes(data.status)) summary.append(facts([
      ["任务池", data.tasks.length], ["QA 记录", data.qa.length], ["待核对登记", data.pending]], true));
    for (const blocker of data.blockers) summary.append(node("p", "blocked-reason", blocker));
    const states = $("task-state"), selected = states.value;
    states.replaceChildren(new Option("全部状态", ""));
    for (const state of new Set(rows.map(({row}) => row.state))) states.add(new Option(stateNames[state] || state, state, false, state === selected));
    $("task-filters").hidden = !rows.length;
    filterTasks();
  }
  function showVersions(data) {
    const compatibility = {matched:"匹配", mismatch:"不匹配", unknown:"未知"};
    $("version-status").textContent = data.message || "";
    const results = $("version-results");
    results.append(facts([["插件安装", data.installed?.version], ["组件版本", data.component_version],
      ["兼容性", compatibility[data.compatibility]]], true));
    for (const [key,label] of [["installed","已安装插件"],["active","当前运行包"],["previous","上一运行包"]]) {
      const item = data[key];
      if (item) results.append(detail(label, item.sha256?.slice(0,12), item.version,
        [["位置", item.path], ["SHA-256", item.sha256]]));
      else results.append(node("p", "help", label + " · 未发现或无法核验"));
    }
    if (data.retained?.length) results.append(detail("保留的构建", "", data.retained.length,
      data.retained.map((id,index) => ["构建 " + (index + 1), id])));
    for (const text of [data.impact,data.management]) if (text) results.append(node("p","help",text));
    $("rollback-panel").hidden = data.status !== "ready" || data.can_rollback !== true;
  }
  function cancelRollback() {
    rollback = null;
    $("rollback-review").hidden = true;
    $("rollback-preview").hidden = false;
    $("rollback-target").textContent = $("rollback-impact").textContent = "";
  }
  function resetPanel() {
    panelOwner.cancel();
    rows = [];
    cancelRollback();
    $("task-filters").hidden = $("rollback-panel").hidden = true;
    for (const id of ["task-summary","task-results","task-count","task-status","version-results","version-status","rollback-status"]) $(id).replaceChildren();
  }
  async function refreshPanel() {
    resetPanel();
    const tasks = section === "tasks", status = $(tasks ? "task-status" : "version-status");
    if (!connection.ready) { status.textContent = "连接已失效，请重新打开管理中心。"; return; }
    if (active.location.host === "antigravity") {
      status.textContent = "当前平台未提供此管理功能。"; return;
    }
    if (tasks && active.location.scope !== "project") {
      status.textContent = embedded && !connection.knownProject ? "请从已验证的项目重新打开管理中心。" : "请将顶部范围切换为「当前项目」以读取任务。";
      return;
    }
    const ticket = panelOwner.begin();
    status.textContent = "正在读取…";
    try {
      const data = await api.management(active.location, tasks ? "task_view" : "version_view", ticket.signal);
      if (!panelOwner.current(ticket)) return;
      if (data.host !== active.location.host) throw new ApiError("invalid_response", "宿主信息不一致，请刷新。");
      if (tasks) showTasks(data); else showVersions(data);
      return data;
    } catch (error) {
      if (panelOwner.current(ticket)) { resetPanel(); status.textContent = error instanceof ApiError ? error.message : "管理数据无效，请刷新。"; }
    }
  }
  function syncPanel() {
    const key = ["tasks","versions"].includes(section) ? section + locationKey(active.location) : null;
    if (key === panelKey) return;
    panelKey = key;
    $("task-query").value = $("task-state").value = "";
    $("task-kind").value = "all";
    if (key) refreshPanel(); else resetPanel();
  }
  async function requestRollback(apply) {
    if (section !== "versions" || mutation || !connection.ready || (apply && !rollback)) return;
    const status = $("rollback-status"), preview = apply ? rollback : null;
    const ticket = panelOwner.begin();
    cancelRollback();
    mutation = true; setControls();
    $("refresh-versions").disabled = $("rollback-preview").disabled = true;
    status.textContent = apply ? "正在回滚…" : "正在核验回滚条件…";
    try {
      const result = await api.management(active.location, "version_rollback", ticket.signal, preview?.confirm);
      if (!panelOwner.current(ticket)) return;
      if (!apply && result.status === "preview" && typeof result.confirm === "string" && result.confirm &&
          result.active?.sha256 && result.previous?.sha256 && result.impact) {
        const build = item => item.version + " · " + item.sha256;
        $("rollback-target").textContent = build(result.active) + " → " + build(result.previous);
        $("rollback-impact").textContent = result.impact + " 请在两分钟内确认。";
        rollback = {confirm:result.confirm, target:result.previous.sha256};
        $("rollback-review").hidden = false;
        $("rollback-preview").hidden = true;
        $("rollback-cancel").focus();
        status.textContent = "";
      } else if (apply && result.status === "rolled_back") {
        const view = await refreshPanel();
        status.textContent = rollbackNotice(preview.target, result, view);
      } else {
        $("rollback-panel").hidden = true;
        status.textContent = result.message || "回滚结果未确认，请刷新版本。";
      }
    } catch (error) {
      $("rollback-panel").hidden = true;
      status.textContent = error.message + " 请刷新版本后核对结果。";
    } finally {
      mutation = false; setControls();
      $("refresh-versions").disabled = $("rollback-preview").disabled = false;
    }
  }
  $("refresh-tasks").addEventListener("click", refreshPanel);
  $("refresh-versions").addEventListener("click", refreshPanel);
  $("task-query").addEventListener("input", filterTasks);
  for (const id of ["task-kind","task-state"]) $(id).addEventListener("change", filterTasks);
  $("rollback-preview").addEventListener("click", () => requestRollback(false));
  $("rollback-confirm").addEventListener("click", () => requestRollback(true));
  $("rollback-cancel").addEventListener("click", () => { cancelRollback(); $("rollback-preview").focus(); });

  function announceSwitch() {
    clearTimeout(switchNoticeTimer);
    const count = [...drafts.values()].reduce((total, draft) => total + draft.count + draft.preferences.count + (draft.activation.dirty ? 1 : 0), 0);
    $("switch-status").textContent = panelKey ? (count ? "已保留 " + count + " 项配置草稿。" : "") :
      describeLocation(active.location) + " · " + kindName() + (count ? "。共 " + count + " 项草稿已按平台、范围与事务保留。" : "");
    $("switch-status").hidden = !$("switch-status").textContent;
    // 只隐藏可推导的导航回执；错误、保存结果和底部当前事务始终可定位。
    switchNoticeTimer = setTimeout(() => { $("switch-status").hidden = true; }, 4000);
  }
  function render() {
    const location = active.location;
    $("current-platform").textContent = HOST_LABELS[location.host];
    $("current-scope").textContent = location.scope === "global" ? "用户级" : "项目 · " + location.project.split("/").filter(Boolean).pop();
    $("project-location-label").textContent = location.scope === "project" ? "项目位置 · " + location.project.split("/").filter(Boolean).pop() : "项目位置";
    for (const tab of document.querySelectorAll("[data-host]")) { const selected = tab.dataset.host === location.host; tab.setAttribute("aria-selected", String(selected)); tab.tabIndex = selected ? 0 : -1; }
    if (embedded) $("embedded-host").textContent = HOST_LABELS[location.host];
    else $("config-panel").setAttribute("aria-labelledby", "tab-" + location.host);
    for (const radio of document.querySelectorAll("input[name=scope]")) radio.checked = radio.value === location.scope;
    for (const nav of document.querySelectorAll("[data-section]")) { if (nav.dataset.section === section && (!nav.dataset.mode || nav.dataset.mode === editorMode)) nav.setAttribute("aria-current", "page"); else nav.removeAttribute("aria-current"); }
    for (const name of ["models", ...Object.keys(panelLabels)]) $("section-" + name).hidden = section !== name;
    $("scope-location").textContent = describeLocation(location);
    $("scope-subtitle").textContent = embedded && !connection.knownProject ? "宿主未提供已验证的当前项目，本次仅可编辑用户级。" :
      location.scope === "global" ? "此平台的所有项目默认使用" : "仅此项目覆盖 · 其他项目继承用户级";
    $("editor-title").textContent = preferenceMode() ? "调用偏好" : "原生定义";
    document.title = kindName() + " · Agent 管理中心";
    if (embedded) $("config-panel").setAttribute("aria-labelledby", section === "models" ? "editor-title" : section + "-title");
    syncPanel();
    $("context-summary").textContent = loading ? "正在读取配置…" : preferenceMode() ? "预计值按偏好推算，原生定义可能优先。尚未观测到实际运行模型。" : "预计值来自宿主定义。尚未观测到实际运行模型。";
    $("inherit-help").textContent = preferenceMode() ? "上层值被覆盖时，可在预览中查看清除后的继承值。" : "留空仅清除对应原生字段。";
    $("editing-help").textContent = preferenceMode() ? "用户通用 → 用户该 Agent → 项目通用 → 项目该 Agent。完整原生定义可能按宿主规则优先。" : "每份原生文件是完整定义；其他范围和插件缓存只读。";
    $("preference-location").textContent = preferenceMode() && active.context?.dispatch_preferences?.source_path ? "偏好保存位置：" + active.context.dispatch_preferences.source_path : "";
    $("save-result").textContent = active.lastSave;
    $("technical-location").textContent = describeLocation(location) + " · revision " + (active.context?.revision || "未读取") + " · 目录来源 " + (active.context?.catalog_source_stamp || "未确认");
    $("native-heading").hidden = true; $("open-native").hidden = true;
    $("refresh-catalog").hidden = !preferenceMode(); $("refresh-native").hidden = preferenceMode();
    $("preference-sheet").hidden = !preferenceMode(); $("native-layout").hidden = preferenceMode();
    $("secondary-links").hidden = !preferenceMode();
    $("list-title").firstChild.textContent = preferenceMode() ? "逐 Agent 覆盖 " : "原生定义 ";
    $("native-readonly-summary").hidden = true;
    renderModels(); renderCapabilities(); renderDiagnostics(); renderActivation(); renderRows(); updateBatchEfforts(); setControls();
    connection.remember?.(location, section === "models" ? preferenceMode() ? "preferences" : "native" : section);
  }
  async function loadContext(announce = false) {
    const draft = active; const ticket = loadOwner.begin(); loading = true; render();
    if (!connection.ready) {
      // 失效后仍允许检查/切换目标，但任何导航都必须保留可执行的重开说明，
      // 不能清掉错误后呈现一个仿佛可以重新读取或保存的空编辑面。
      loading = false; render();
      message("连接未建立或已失效；当前平台与项目目标已保留，禁止保存。" +
        (embedded ? globalThis.ConsoleMcpConnection.REOPEN : globalThis.ConsoleConnection.REOPEN), "error");
      return;
    }
    try {
      const context = await api.context(draft.location, ticket.signal);
      if (!loadOwner.current(ticket) || active !== draft) return;
      draft.accept(context);
      // 初次载入与普通导航由上下文/底部状态说明；只在用户明确重新读取后给出持续回执，
      // 避免把常规读成功变成占据编辑首屏的重复提示。错误仍始终就近保留。
      if (announce) message(draft.anyDirty ? "配置已重新读取；当前草稿已保留，请再次预览后保存。重新读取不会重新加载宿主。" : "配置已重新读取；宿主会话未重新加载，实际运行未验证。");
    } catch (error) {
      if (!loadOwner.current(ticket) || active !== draft || error.code === "cancelled") return;
      if (!connection.ready) draft.conflicted = true;
      message(error.message + (draft.context ? " 当前显示的是上次读取的配置。" : ""), "error");
    } finally { if (loadOwner.current(ticket) && active === draft) { loading = false; render(); } }
  }
  function switchTo(location, initialContext) {
    choices.close(false); closeContextMenus();
    catalogLoader.cancel(); previewOwner.cancel(); refreshing = false;
    const key = locationKey(location);
    if (!drafts.has(key)) drafts.set(key, new Draft(location));
    active = drafts.get(key);
    if (location.scope === "project") $("project-path").value = location.project;
    message("");
    if (initialContext) { active.accept(initialContext); render(); }
    else loadContext();
    announceSwitch();
  }
  function askDecision(action) {
    decision = action; decisionTrigger = document.activeElement;
    $("confirm-decision").textContent = "放弃草稿";
    $("cancel-decision").textContent = "继续编辑";
    $("draft-dialog").showModal(); $("cancel-decision").focus();
  }
  function restoreDecisionFocus() {
    const operable = control => control?.isConnected && !control.disabled && control.getClientRects().length > 0;
    if (operable(decisionTrigger)) { decisionTrigger.focus(); return; }
    // 确认放弃会清空当前事务并重绘，原“放弃”按钮随之禁用。
    // 原生 dialog 的返回焦点不能保证这一步之后仍可操作，因此回到当前事务的真实编辑控件；
    // 取消/Esc 没有清草稿，仍优先保留有效的原触发器，不改变用户键盘位置。
    const candidates = section === "activation" ? [$("activation-state-picker")] :
      [...document.querySelectorAll("#section-models .picker-trigger")];
    const target = candidates.find(operable) ||
      [...document.querySelectorAll("[data-section][aria-current='page']")].find(operable);
    target?.focus();
  }
  function requestSwitch(location) {
    if (mutation || locationKey(location) === locationKey(active.location)) { render(); return; }
    if (embedded && (location.host !== active.location.host ||
        (location.scope === "project" && (!connection.knownProject || connection.knownProject !== location.project)))) { render(); return; }
    if (location.scope === "project" && !validProject(location.project)) {
      render(); message("请填写不含 .. 的项目绝对路径，再点击“载入项目”。", "error"); $("project-menu").open = true; $("project-path").focus(); return;
    }
    switchTo(location);
  }
  function ensureCatalog() {
    // 焦点事件只对相同失败来源尝试一次，避免重绘/返回焦点形成请求循环；
    // 用户预览始终可重新尝试，因此一次临时失败不会要求先手动刷新目录。
    if (!currentCatalog() && active.catalogAttempt !== (active.context?.catalog_source_stamp || active.context?.revision)) return refreshCatalog(false);
    return Promise.resolve(currentCatalog());
  }
  async function refreshCatalog(force = true) {
    if (!connection.ready || loading || mutation) return null;
    const draft = active;
    if (!force && currentCatalog() && !catalogLoader.inflight) return currentCatalog();
    const previousFailure = draft.catalogFailure && catalogFailureMessage(draft.catalogFailure);
    if (force && catalogLoader.inflight?.draft !== draft) message("正在读取模型目录…");
    try {
      const catalog = await catalogLoader.load(draft, force);
      if (active === draft && catalog) {
        if (force) message("模型目录已刷新。");
        else if (previousFailure === $("feedback").textContent) message("");
      }
      return catalog;
    } catch (error) {
      if (active !== draft || error.code === "cancelled" || !connection.ready) return null;
      message(catalogFailureMessage(error.message), "error");
      return null;
    }
  }
  function catalogFailureMessage(reason) {
    return reason + " 目录读取失败，已有选择与草稿已保留。";
  }
  function renderPreview(value, reset, kind = "model") {
    choices.close(false);
    const activation = kind === "workflow_activation";
    const preferences = kind === "dispatch_preferences";
    const changes = $("preview-changes-list"); changes.replaceChildren();
    const shownBlockers = new Set();
    $("preview-title").textContent = activation ? "确认工作流启停" : preferences ? reset ? "确认清除本范围调用偏好" : "确认调用偏好更改" : reset ? "确认清除本范围模型覆盖" : "确认模型配置更改";
    $("preview-location").textContent = describeLocation(active.location);
    for (const change of value.changes) {
      if (activation) {
        const item = node("section", "change-item"); item.append(node("h3", "", "工作流插件 · " + change.plugin_id));
        item.append(node("p", "location", change.source_path));
        if (change.scope === "project" && active.location.host === "claude") item.append(node("p", "help", "仅本机当前项目（local）。"));
        const values = node("div", "change-values");
        for (const [label, raw] of [["保存前", change.before], ["保存后", change.after]]) {
          const part = node("div"); part.append(node("small", "", label), node("span", "", activationLabel(raw))); values.append(part);
        }
        item.append(values, node("p", "change-effective", "已观察配置结果：" + activationLabel(change.effective_before) + " → " + activationLabel(change.effective_after)));
        if (change.after === "inherit" && change.scope === "project" && active.location.host === "claude") {
          item.append(node("p", "help", "移除本层覆盖后仍可能继承共享项目设置。"));
        }
        changes.append(item); continue;
      }
      const identity = preferences ? change.target : change.role;
      const row = (preferences ? active.preferences : active).row(identity);
      const item = node("section", "change-item"); item.append(node("h3", "", (row?.name || identity) + " · " + FIELD_LABELS[change.field]));
      if (row) item.append(node("p", "help", sourceLabel(row.origin) + " · " + sourceLabel(row.scope) + " · " + identity));
      const values = node("div", "change-values");
      for (const [label, raw] of [["保存前", change.before], ["保存后", change.after]]) {
        const part = node("div"); part.append(node("small", "", label), node("span", "", fieldValue(raw))); values.append(part);
      }
      item.append(values);
      const distinctValues = change.effective_before !== change.before || change.effective_after !== change.after;
      const effectiveValues = distinctValues ? (preferences ? "解析偏好：" : "定义值：") +
        fieldValue(change.effective_before) + " → " + fieldValue(change.effective_after) + " · " : "";
      const sources = change.source_before === change.source_after ? sourceLabel(change.source_before) :
        sourceLabel(change.source_before) + " → " + sourceLabel(change.source_after);
      item.append(node("p", "change-effective", effectiveValues + "来源：" + sources));
      if (preferences && identity !== "*" && row?.invoke_name_verified === false && row.blocked_reason && !shownBlockers.has(identity)) {
        shownBlockers.add(identity);
        item.append(node("p", "blocked-reason", invocationReasonText(row.blocked_reason)));
      }
      changes.append(item);
    }
    if (!value.changes.length) changes.append(node("p", "help", "此范围没有需要保存的字段更改。"));
    const notices = previewNotices(value, kind);
    message(notices.status || "", notices.tone, $("preview-status"));
    $("preview-effect").textContent = notices.effect;
    const recovery = $("preview-activation-recovery");
    recovery.open = false;
    recovery.hidden = !activation || !value.changes.some(change => change.after === "disabled" || change.effective_after === "disabled");
    if (!recovery.hidden) renderActivationRecovery($("preview-recovery-steps"), active.activation.saved);
    const warnings = $("warning-list"); warnings.replaceChildren();
    for (const warning of notices.warnings) warnings.append(node("li", "", warning));
    if (reset && (preferences ? active.preferences.dirty : active.dirty)) {
      warnings.append(node("li", "", "确认清除将替代当前范围的草稿。"));
    }
    $("preview-warnings").hidden = !warnings.childElementCount;
    $("preview-body").setAttribute("aria-label", "预览与保存明细");
    $("close-preview").hidden = false;
    $("confirm-apply").hidden = false;
    $("confirm-apply").disabled = !value.changes.length;
    $("cancel-preview").textContent = "取消";
    message("", "info", $("apply-feedback"));
    $("apply-results").replaceChildren(); $("apply-results").hidden = true;
  }
  function showPreviewDialog() {
    $("preview-dialog").showModal();
    // Sandboxed frames can block declarative autofocus; focus the title only when opening the dialog.
    $("preview-title").focus();
    $("preview-body").scrollTop = 0;
  }
  function setPreviewResultMode(title) {
    $("preview-title").textContent = title;
    $("preview-body").setAttribute("aria-label", "保存与恢复明细");
    $("close-preview").hidden = true;
    $("confirm-apply").hidden = $("confirm-apply").disabled = true;
    $("cancel-preview").textContent = "关闭结果";
  }
  async function openPreview(reset = false, kind = editorMode) {
    choices.close(false);
    const activation = kind === "workflow_activation";
    const preferences = kind === "dispatch_preferences";
    if (!connection.ready || !active.context || mutation || loading) return;
    const intendedDraft = active;
    if (!activation) {
      // 首次无缓存、来源过期和已有读取均走同一准备入口；有效缓存直接复用。
      // 保留本次预览意图等待目录完成，随后才根据当前来源重算的状态校验兼容性。
      const catalog = await refreshCatalog(false);
      // 读取目录期间可切换范围或编辑入口；原预览意图不能晚到并应用到另一个范围。
      if (active !== intendedDraft || editorMode !== kind || section !== "models" || mutation || loading) return;
      if (!catalog) return;
      const invalid = [...document.querySelectorAll("#section-models [aria-invalid='true']")].find(control => !control.disabled);
      if (invalid) { message("推理值与当前模型不兼容，请重选或清除后再预览。", "error"); (invalid.hidden ? $(invalid.id + "-picker") : invalid)?.focus(); return; }
    }
    if (active.conflicted || (activation && (!active.activation.dirty || active.activation.saved?.writable !== true))) return;
    if (!activation && !reset && (preferences ? active.preferences : active).unavailableEdits.length) { message("部分草稿对应的 Agent 已消失或变为只读，请先放弃草稿。", "error"); return; }
    loadOwner.cancel();
    catalogLoader.cancel(); refreshing = false;
    const draft = active; const ticket = previewOwner.begin(); mutation = true; dialogTrigger = document.activeElement; setControls();
    try {
      const value = activation ? await api.previewActivation(draft.location, draft.context.revision, draft.activation.value, ticket.signal) : preferences ? await api.previewPreferences(draft.location, draft.context.revision, reset ? {} : draft.preferences.payload(), reset, ticket.signal) : await api.preview(draft.location, draft.context.revision, reset ? {} : draft.payload(), reset, ticket.signal);
      if (!previewOwner.current(ticket) || active !== draft) return;
      preview = { value, draft, kind }; renderPreview(value, reset, kind);
      showPreviewDialog();
    } catch (error) {
      if (!previewOwner.current(ticket) || active !== draft || error.code === "cancelled") return;
      if (error.code === "conflict") draft.conflicted = true;
      message(error.message + (error.code === "conflict" ? " 草稿已保留，请点击“重新读取”后再次预览。" : ""), "error");
    } finally { mutation = false; setControls(); }
  }
  function closePreview() {
    if (mutation) return;
    $("preview-dialog").close(); preview = null;
    restorePreviewFocus();
  }
  function restorePreviewFocus() {
    // 冲突/部分失败后原预览按钮会禁用，焦点应回到可继续恢复的重新读取入口。
    if (dialogTrigger?.isConnected && !dialogTrigger.disabled) { dialogTrigger.focus(); return; }
    // 成功保存后预览按钮会禁用，此时继续留在当前事务编辑面；只有来源冲突才去重新读取。
    // 可见增强按钮接管焦点，不能聚焦已隐藏的原生字段或无故切换到另一分类。
    if (!active.conflicted) {
      const control = section === "activation" ? $("activation-state-picker") : document.querySelector("#section-models .picker-trigger:not(:disabled)");
      if (control && !control.disabled && control.getClientRects().length) { control.focus(); return; }
    }
    if (active.conflicted && !$("recovery-context").hidden) { $("recovery-context").focus(); return; }
    if (embedded) { $("scope-switch").focus(); return; }
    section = "diagnostics"; render(); $("reload-context").focus();
  }
  function renderSaveDetails(result, draft) {
    const details = $("apply-results"); details.replaceChildren();
    details.append(node("h3", "", "逐项保存与保留资料"));
    details.append(node("p", "", "文件保存标志：" + (result.saved ? "服务报告已保存" : "服务未确认完整保存")));
    const flags = [["published", "新内容正式发布"], ["namespace_touched", "文件命名空间变动"], ["temporary_visibility_gap", "曾出现短暂可见性缺口"]];
    for (const [key, label] of flags) if (own(result, key)) details.append(node("p", "", label + "：" + (result[key] ? "是" : "否")));
    if (result.finalization_failed === true) details.append(node("p", "", "最终收尾未完成：已发生的发布与命名空间变动仍以本收据为准；当前位置可能未核实。"));
    if (result.effect.kind !== "dispatch_preferences" && typeof result.effect.pending_reload === "boolean") {
      details.append(node("p", "", result.effect.pending_reload ? "宿主状态：待重新加载" : "宿主状态：未声明待重载，实际加载仍未观察"));
    }
    if (typeof result.retention_policy === "string") details.append(node("p", "", "保留策略：" + (result.retention_policy === "until_explicit_safe_cleanup_contract" ? "等待明确的安全清理约定；本页只展示资料" : result.retention_policy)));
    for (const directory of result.created_directories || []) details.append(node("p", "", "请求期间创建过的目录（原声明位置，当前位置请自行核对）：" + directory));
    for (const entry of result.created_files || []) {
      const item = node("section", "recovery-item");
      item.append(node("p", "", "首次创建文件：" + entry.role + " · " + (entry.published ? "已发生发布" : "未报告发布")),
        node("p", "", (entry.location_status === "unknown" ? "原声明路径（当前位置未核实）：" : "收尾时核实路径：") + entry.target),
        node("p", "", entry.recovery_action));
      details.append(item);
    }
    for (const entry of result.results || []) {
      const row = draft.row(entry.role);
      details.append(node("p", "", (row?.name ? row.name + "（" + entry.role + "）" : entry.role) + "：" + (SAVE_LABELS[entry.status] || entry.status)));
    }
    for (const entry of result.recovery || []) {
      const recovery = node("div", "recovery-item");
      const kind = entry.kind === "preview_preimage" ? "预览前像副本（与原文件对象分开）" : entry.kind === "isolated_object" ? "隔离保留对象（原文件或外部对象）" : entry.kind ? "保留对象 · " + entry.kind : "保留对象（类型未提供）";
      recovery.append(node("p", "", "资料类型：" + kind), node("p", "", "原声明目标路径：" + entry.target));
      if (entry.location_status === "unknown") {
        recovery.append(node("p", "", "保留资料当前位置：未知；父目录位置未完成核实，服务未扫描查找。"),
          node("p", "", "保留资料原声明位置（非当前位置）：" + entry.declared_backup));
      } else {
        recovery.append(node("p", "", "保留资料路径（收尾时核实，只读）：" + entry.backup));
      }
      if (Array.isArray(entry.observed_identity)) recovery.append(node("p", "", "观察到的对象身份（设备号 / inode）：" + entry.observed_identity.slice(0, 2).join(" / ")));
      if (Array.isArray(entry.container_identity)) recovery.append(node("p", "", "观察到的容器身份（设备号 / inode）：" + entry.container_identity.join(" / ")));
      const hashLabel = entry.sha256_semantics === "immutable_preview_bytes" || entry.kind === "preview_preimage" ? "预览副本 SHA256" : entry.sha256_semantics === "observed_at_isolation_not_current" || entry.kind === "isolated_object" ? "隔离时观察 SHA256（非当前内容）" : "服务记录 SHA256（观察时点未提供）";
      recovery.append(node("p", "", hashLabel + "：" + (typeof entry.sha256 === "string" ? entry.sha256 : "服务未提供摘要")));
      if (typeof entry.content_may_change === "boolean") recovery.append(node("p", "", entry.content_may_change ? "对象内容：可能继续变化" : "对象内容：服务声明为不可变副本"));
      if (typeof entry.object_role === "string") recovery.append(node("p", "", "对象来源：" + (entry.object_role === "target_at_initial_isolation" ? "首次隔离时的目标对象" : entry.object_role === "target_at_rollback_isolation" ? "回滚隔离时的目标对象" : entry.object_role)));
      const permission = value => value === null ? "未知或不适用" : "0" + value.toString(8).padStart(3, "0");
      if (own(entry, "container_mode")) recovery.append(node("p", "", "隔离容器权限：" + permission(entry.container_mode)));
      if (own(entry, "original_mode")) recovery.append(node("p", "", "原对象权限：" + permission(entry.original_mode)));
      if (entry.kind === "isolated_object") recovery.append(node("p", "", "隔离对象可能继续被已有文件描述符修改；摘要仅表示服务观察时的内容。"));
      details.append(recovery);
    }
    const cleanupLabel = result.cleanup_pending_location_status === "unknown" ? "待清理暂存文件原声明位置（当前位置未核实）：" : "待清理的暂存文件：";
    for (const path of Array.isArray(result.cleanup_pending) ? result.cleanup_pending : []) if (typeof path === "string") details.append(node("p", "", cleanupLabel + path));
    const serviceError = typeof result.error === "string" ? result.error : object(result.error) && typeof result.error.message === "string" ? result.error.message : null;
    if (serviceError) details.append(node("p", "", "服务错误：" + serviceError));
    if (typeof result.context_diagnostic === "string") details.append(node("p", "", "回读诊断：" + result.context_diagnostic));
    details.hidden = false;
  }
  function applyReloadState(result) {
    if (result.effect.kind === "dispatch_preferences") {
      return result.saved === true && result.effect.saved !== false ? "供后续派发读取" : "后续派发的偏好尚未确认";
    }
    return result.effect.pending_reload === true ? "宿主待重新加载（内容发布或命名空间曾变动）" : "宿主重新加载状态未知";
  }
  function showApplyAttention(result, draft, error, kind = "model") {
    const failed = Boolean(error) || applyFailed(result);
    if (result.context) draft.accept(result.context, failed ? false : kind);
    draft.conflicted = failed || !result.context; preview = null;
    draft.lastSave = failed ? "保存未完整确认 · 逐项收据已保留" : "已保存 · 实际运行未验证";
    draft.receipt = {result, error};
    renderSaveDetails(result, draft);
    const reportedSaved = result.saved === true && result.effect.saved !== false && !result.partial_failure && (result.results || []).every(row => row.status === "saved");
    const mixed = !error && reportedSaved && own(result, "error");
    const cleanup = Boolean(result.cleanup_pending?.length);
    const summary = mixed ? "服务报告文件已保存，同时返回错误或清理事项。请检查逐项结果与保留资料，关闭结果后重新读取。" : failed ?
      (result.finalization_failed === true && result.published === true ? "新内容已发生发布，但完整请求的最终收尾未获确认。" : "配置未完整保存。") +
      "请检查逐项结果与保留资料；当前编辑已保留，关闭结果后重新读取。" : "配置已保存。" + (cleanup ? "另有暂存文件待清理。" : "") + "服务保留的原文件对象与前像资料如下。";
    const errorText = error ? (error.status ? "HTTP " + error.status + "：" : "") + error.message + " " : "";
    message(errorText + summary + " " + applyReloadState(result) + "。实际运行未验证。", mixed || (!failed && cleanup) ? "warning" : failed ? "error" : "success", $("apply-feedback"));
    render();
  }
  async function applyPreview() {
    if (!connection.ready || !preview || mutation) return;
    const plan = preview; mutation = true; $("confirm-apply").disabled = true;
    $("confirm-apply").textContent = "正在保存…";
    $("cancel-preview").disabled = true; $("close-preview").disabled = true; setControls();
    message("正在保存，请等待服务端确认。", "info", $("apply-feedback"));
    $("preview-body").scrollTop = 0;
    $("preview-body").focus();
    try {
      const result = await api.apply(plan.value.preview_id, plan.draft.location);
      const reload = applyReloadState(result);
      const readback = savedReadbackNotice(result);
      if (readback) {
        // 保存成功仍可能回读失败并同时附带恢复或清理资料。优先提示重新读取，
        // 保留服务收据和旧基线上的草稿，不能按普通保存成功解锁编辑。
        plan.draft.conflicted = true; preview = null;
        plan.draft.lastSave = "已保存 · 配置回读失败";
        plan.draft.receipt = {result};
        renderSaveDetails(result, plan.draft);
        render();
        message(readback.text + " " + reload + "。实际运行未验证。", readback.tone, $("apply-feedback"));
      } else if (applyNeedsAttention(result)) {
        showApplyAttention(result, plan.draft, undefined, plan.kind);
      } else {
        plan.draft.accept(result.context, plan.kind);
        plan.draft.lastSave = "已保存 · " + reload + " · 实际运行未验证";
        const gap = result.temporary_visibility_gap === true ? " · 文件曾有短暂可见性缺口" : "";
        const savedKind = plan.kind === "workflow_activation" ? "工作流启停" : plan.kind === "dispatch_preferences" ? "调用偏好" : "原生字段";
        message(savedKind + "已保存 · " + reload + gap + " · 实际运行未验证。", "success");
        preview = null; $("preview-dialog").close(); render();
      }
    } catch (error) {
      // apply 的计划可能已被服务端消费，网络失败不能重发旧 ID 或伪报保存失败。
      // 保留草稿，关闭后重新读取、重新预览；409 也必须用新 revision 形成新计划。
      preview = null; plan.draft.conflicted = true;
      plan.draft.lastSave = "保存结果未确认 · 请重新读取并核对收据";
      if (error.receipt) showApplyAttention(error.receipt, plan.draft, error, plan.kind);
      else message(error.message + " 保存结果未确认；草稿已保留。请关闭预览，重新读取配置后再预览。", "error", $("apply-feedback"));
    } finally {
      mutation = false; $("confirm-apply").textContent = "确认保存";
      $("cancel-preview").disabled = false; $("close-preview").disabled = false;
      setControls();
      if (!$("preview-dialog").open) restorePreviewFocus();
      else {
        setPreviewResultMode($("apply-results").hidden ? "保存结果" : "保存收据与恢复资料");
        $("preview-body").scrollTop = 0;
      }
    }
  }

  for (const tab of document.querySelectorAll("[data-host]")) {
    tab.addEventListener("click", () => { requestSwitch({ ...active.location, host: tab.dataset.host }); closeContextMenus(); $("platform-switch").focus(); });
    tab.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      event.preventDefault(); const tabs = [...document.querySelectorAll("[data-host]")]; const index = tabs.indexOf(tab);
      // 数据读取并非即时，方向键仅移动焦点，Enter/Space 激活以遵循手动 Tab 模式。
      const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (index + (["ArrowRight", "ArrowDown"].includes(event.key) ? 1 : -1) + tabs.length) % tabs.length;
      tabs.forEach((item, i) => { item.tabIndex = i === next ? 0 : -1; }); tabs[next].focus();
    });
  }
  for (const radio of document.querySelectorAll("input[name=scope]")) radio.addEventListener("change", () => {
    closeContextMenus();
    const project = embedded ? connection.knownProject : $("project-path").value.trim();
    if (!embedded && radio.value === "project" && !validProject(project)) { requestSwitch({host:active.location.host, scope:"project", project}); return; }
    requestSwitch({host:active.location.host, scope:radio.value, ...(radio.value === "project" ? {project} : {})});
    $("scope-switch").focus();
  });
  $("project-form").addEventListener("submit", event => {
    event.preventDefault(); if (event.isComposing) return;
    const project = $("project-path").value.trim();
    requestSwitch({host:active.location.host, scope:"project", project});
    // 有效载入会收起项目披露；焦点回到持续可见的项目入口，非法输入仍保留就近修正位置。
    if (validProject(project)) $("project-toggle").focus();
  });
  for (const nav of document.querySelectorAll("[data-section]")) nav.addEventListener("click", () => {
    if (embedded && !["models","tasks","versions"].includes(nav.dataset.section)) return;
    choices.close(false); section = nav.dataset.section;
    if (nav.dataset.mode) editorMode = nav.dataset.mode;
    render(); announceSwitch();
  });
  $("native-search").addEventListener("input", () => {
    // 搜索只改变清单投影，不更新FieldDraft，也不以筛选首项替代当前选定稳定身份。
    nativeDefinitions.search(locationKey(active.location), $("native-search").value); renderNative(); setControls();
  });
  $("refresh-native").addEventListener("click", reloadContext);
  function setEditorMode(mode) { choices.close(false); editorMode = mode; render(); announceSwitch(); }
  $("open-native").addEventListener("click", () => { setEditorMode("model"); $("back-preferences").focus(); });
  $("back-preferences").addEventListener("click", () => { setEditorMode("dispatch_preferences"); document.querySelector("#default-settings .picker-trigger")?.focus(); });
  $("batch-toggle").addEventListener("click", () => { $("batch-panel").hidden = !$("batch-panel").hidden; $("batch-toggle").setAttribute("aria-expanded", String(!$("batch-panel").hidden)); });
  function reloadContext() {
    // context 内的来源指纹决定缓存是否仍有效；相同来源复用，变化只失效目录，不碰草稿。
    catalogLoader.cancel(); refreshing = false; active.catalogAttempt = null; loadContext(true);
  }
  $("reload-context").addEventListener("click", reloadContext);
  $("recovery-context").addEventListener("click", reloadContext);
  $("view-receipt").addEventListener("click", () => {
    if (!active.receipt || mutation) return;
    dialogTrigger = document.activeElement; preview = null;
    $("preview-location").textContent = describeLocation(active.location);
    $("preview-changes-list").replaceChildren(); $("preview-warnings").hidden = true; $("preview-activation-recovery").hidden = true;
    message("", "info", $("preview-status"));
    message("", "info", $("apply-feedback"));
    renderSaveDetails(active.receipt.result, active);
    $("preview-effect").textContent = "收据记录文件保存情况。恢复资料供核对，需手动处理。实际运行未验证。";
    setPreviewResultMode("保存收据与恢复资料");
    showPreviewDialog();
  });
  $("refresh-catalog").addEventListener("click", () => refreshCatalog());
  $("activation-state").addEventListener("change", () => { active.activation.set($("activation-state").value); renderActivation(); setControls(); });
  $("preview-changes").addEventListener("click", () => openPreview(false, section === "activation" ? "workflow_activation" : editorMode));
  $("reset-platform").addEventListener("click", () => {
    if (embedded) return;
    for (const row of editorRows().filter(writable)) for (const field of FIELDS) editorDraft().set(row.role, field, null);
    render(); message("本范围字段已在草稿中清除；预览保存后才记录，其他事务保留。");
  });
  $("discard-draft").addEventListener("click", () => {
    const activation = section === "activation";
    const draft = activation ? active.activation : editorDraft();
    askDecision(() => { draft.clear(); render(); message("当前事务草稿已放弃；其他事务和已保存配置保留。"); });
    $("draft-dialog-title").textContent = "放弃" + kindName() + "草稿？";
    $("draft-dialog-description").textContent = "只放弃当前平台、范围与事务的草稿；其他草稿和已保存配置保留。";
  });
  $("select-all").addEventListener("change", () => { editorDraft().selected = new Set($("select-all").checked ? visibleRows().filter(writable).map(row => row.role) : []); renderRows(); updateBatchEfforts(); setControls(); });
  for (const id of ["batch-model-enabled", "batch-effort-enabled"]) $(id).addEventListener("change", () => {updateBatchEfforts(); setControls();});
  $("batch-model").addEventListener("input", updateBatchEfforts);
  $("batch-model").addEventListener("focus", ensureCatalog);
  $("batch-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!editorDraft().selected.size || mutation) return;
    for (const id of editorDraft().selected) {
      if ($("batch-model-enabled").checked) editorDraft().set(id, "model", $("batch-model").value || null);
      if ($("batch-effort-enabled").checked && editorCaps().effort !== false) editorDraft().set(id, "effort", $("batch-effort").value || null);
    }
    render(); message("批量更改已加入草稿，请预览后保存。");
  });
  for (const id of ["close-preview", "cancel-preview"]) $(id).addEventListener("click", closePreview);
  $("confirm-apply").addEventListener("click", applyPreview);
  $("preview-dialog").addEventListener("cancel", event => { event.preventDefault(); closePreview(); });
  $("cancel-decision").addEventListener("click", () => { decision = null; $("draft-dialog").close(); restoreDecisionFocus(); });
  $("confirm-decision").addEventListener("click", () => { const action = decision; decision = null; $("draft-dialog").close(); action?.(); restoreDecisionFocus(); });
  $("draft-dialog").addEventListener("cancel", event => { event.preventDefault(); decision = null; $("draft-dialog").close(); restoreDecisionFocus(); });
  // 原生showModal负责背景inert及模态焦点语义；关闭后的业务焦点仍由对应恢复函数判定。
  window.addEventListener("beforeunload", event => {
    if ([...drafts.values()].some(draft => draft.anyDirty) || mutation) { event.preventDefault(); event.returnValue = ""; }
  });
  window.addEventListener("pagehide", () => { choices.close(false); if (choices.frame) cancelAnimationFrame(choices.frame); clearTimeout(switchNoticeTimer); clearTimeout(connectionExpiryTimer); loadOwner.cancel(); catalogLoader.cancel(); previewOwner.cancel(); });
  const contextMenus = [$("platform-menu"), $("scope-menu"), $("project-menu")];
  function closeContextMenus() { for (const menu of contextMenus) menu.open = false; }
  bindContextMenus(contextMenus, document, () => choices.close(false));
  $("platform-switch").addEventListener("keydown", event => {
    if (event.key === "ArrowDown") { event.preventDefault(); $("platform-menu").open = true; $("tab-" + active.location.host).focus(); }
  });
  for (const id of ["batch-model", "batch-effort", "activation-state"]) choices.attach($(id));
  api.onInvalidConnection = () => {
    // 身份失效立即撤销所有待显示请求和可写入口，保留当前目标及未提交草稿供恢复说明。
    loadOwner.cancel(); catalogLoader.cancel(); previewOwner.cancel(); loading = false; refreshing = false;
    if (active) { active.conflicted = true; choices.close(false); setControls(); }
    $("confirm-apply").disabled = true;
    message("连接已失效，禁止保存；当前平台与项目目标和未提交草稿已保留。" +
      (embedded ? globalThis.ConsoleMcpConnection.REOPEN : globalThis.ConsoleConnection.REOPEN), "error");
  };
  if (embedded) {
    const retry = $("embedded-retry");
    const status = $("embedded-status");
    const page = document.querySelector("main");
    let previousHeight = 0;
    let resizeFrame = 0;
    const syncHeight = () => {
      if (!connection.ready || resizeFrame) return;
      resizeFrame = requestAnimationFrame(() => {
        resizeFrame = 0;
        const height = Math.ceil(page.getBoundingClientRect().height);
        if (height > 0 && height !== previousHeight) { previousHeight = height; connection.resize(height); }
      });
    };
    const observer = new ResizeObserver(syncHeight);
    observer.observe(page);
    connection.onDisconnect = api.onInvalidConnection;
    window.addEventListener("pagehide", () => { observer.disconnect(); cancelAnimationFrame(resizeFrame); connection.close(); });
    async function startEmbedded() {
      retry.disabled = true;
      message("正在读取宿主配置…", "info", status);
      try {
        await connection.start();
        syncHeight();
        const context = await api.context();
        const {host, scope, project} = context;
        connection.knownProject = scope === "project" ? project : null;
        $("embedded-startup").hidden = true;
        $("embedded-host").hidden = false;
        $("config-panel").setAttribute("role", "region");
        $("config-panel").setAttribute("aria-labelledby", "editor-title");
        document.body.dataset.connected = "true";
        switchTo({host, scope, ...(project ? {project} : {})}, context);
      } catch (error) {
        message(error.message + (error.code === "timeout" ? " 请稍后重试或在宿主中重新打开模型设置。" : ""), "error", status);
        retry.hidden = false;
        retry.disabled = false;
      }
    }
    retry.addEventListener("click", startEmbedded);
    $("embedded-startup").hidden = false;
    startEmbedded();
    return;
  }
  (async () => {
    const fragment = new URLSearchParams(window.location.hash.slice(1));
    let failure = null;
    try { await connection.start(fragment); } catch (error) { failure = error; }
    if (connection.ready) {
      // 固定绝对期限到达时主动关闭可写入口；不自动续签，不等待用户下一次写入才报告过期。
      connectionExpiryTimer = setTimeout(() => { connection.clear(); api.onInvalidConnection(); }, Math.max(0, connection.session.expires_at - Date.now()));
    }
    const initial = connection.initial;
    editorMode = initial.view === "native" ? "model" : "dispatch_preferences";
    section = own(panelLabels, initial.view) ? initial.view : "models";
    // 只填回项目导航输入，不改变当前 API 范围，也不恢复任何未保存草稿。
    $("project-path").value = initial.project || connection.knownProject || "";
    switchTo(initial);
    if (failure) message(failure.message, "error");
    else if (!connection.storageAvailable) message("浏览器拒绝会话存储；当前页面可继续使用内存连接。刷新后须显式运行 xy-workflow:xy-config 重新打开。", "warning");
  })();
})();
