## 官方 Antigravity 插件资源边界

从实际加载组件的物理位置解析根目录：Skill 目录上两级，`agents/` 或 `rules/` 上一级。
使用同根 `PLUGIN.md`、`product/WORKFLOW.md`、`roles/` 与 `platforms/shared/skills/`。
当前实例中同一物理来源、同一版本、仍完整可用的原文直接复用。截断时按缺失行范围续读，
或使用同根 `platforms/shared/skills/xy-workflow/references/runtime-records.md#完整读取必需长文` 的分页入口。
核对所需范围完整连续覆盖，不重复读取已覆盖内容。明确全文或重读的要求照常。

每次独立调用使用 `bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py`。
用 `resource` 解析包内路径；已授权 helper 用 `helper --project <absolute-project> <helper> <args>`。
解释器入口只选已有 Python 3.11+。以 `plugins/project_context.py inspect` 核对实际项目适配器，
复用已验 `project.yaml` 或显式 apply `.awf/project.yaml`；`init --adapter` 传同一文件。
项目文档与记录属于实际项目；插件启用由宿主处理。

原生操作按 `platforms/antigravity/references/pm-integration.md` 定位当前阶段。
PM 实际派发使用 `pool handoff` 的完整 Prompt、当前偏好和真实回执。
Writer 交付读 `platforms/antigravity/references/pm-integration.md#writer-completion`；Full 独立 QA 读同一文件的 `#full-qa-closeout`。
Reviewer 审查方法有缺口时读 `Native review method`。PM 沿原帮助命令核对并回写真实状态。
已确认的原生选择器来自本包 `agents/`；通用入口须交付当前完整角色正文，未知同名标签不证明角色、模型或隔离。
工作代理以 `instance_policy: fresh`、`context_policy: handoff_only` 接收当前完整包。不得继承 PM 或其他代理历史。

以 `product/command_identity.json` 为公开身份依据，`agent-desktop` 保留上游原名。
选中包内上游 Skill 时，读完适配和同包原文；沿用现有权限。
此适配不授予业务批准、写权限或 QA PASS。活动任务使用已核验物理来源，拒绝中央
`runtime_binding` 与中央项目标记。无真实宿主证据时保留 `runtime_verified: false`。
