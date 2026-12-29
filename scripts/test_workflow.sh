#!/usr/bin/env bash
# 唯一 unittest 入口：使用源包物理根和已有解释器选择器，不下载依赖或改变宿主配置。
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
# 源码测试不继承调用方的 Codex 线程或已安装读取器根。宿主夹具仍按场景
# 显式传入原生身份和安装根，包括身份冲突与物理根不匹配的反例。
unset CODEX_THREAD_ID AGENT_WORKFLOW_PLUGIN_ROOT
SCRIPT_DIR="$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PACK_DIR="$(CDPATH= cd -P -- "${SCRIPT_DIR}/.." && pwd -P)"
cd -- "${PACK_DIR}"
# exec 使测试失败/中断直接成为入口的退出状态；不加重试，也不吞掉 unittest 输出。
exec bash "${PACK_DIR}/lib/python_runtime.sh" -B -X utf8 - "$@" <<'PY'
import argparse
from collections import Counter, defaultdict
import importlib
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import sys
import tempfile
import unicodedata
import unittest

# stdin 启动的 Python 以空串表示实时 cwd。把它替换为上方已切入的物理源包根，
# 使测试进入临时项目后延迟导入的 lib、product 仍来自本仓，也兼容已禁用空串的解释器。
sys.path[:] = [str(Path.cwd()), *(entry for entry in sys.path if entry)]


def modules(package, *names):
    return tuple(f"tests.{package}.test_{name}" for name in names)


# 每个模块只登记一次，共享模块同时列出适用产品。限定名使同名新文件不能顶替已登记模块。
OWNERSHIP = {
    ("plugin",): (
        *modules("documents", "context_read", "project_reading"),
        *modules("harness", "452_cleanup_boundary", "452_faults", "452_handoff_projection",
                 "452_receipts", "maintenance_452", "session_storage_continuity"),
        *modules("harness.contracts", "astra_instruction_adaptation", "plugin_maintenance_contract",
                 "pm_dispatch_contract", "rule_boundary_contracts", "shared_memory_contract",
                 "task_assessment", "workflow_authorities"),
        *modules("harness.delivery", "native_usage"),
        *modules("harness.dispatch", "compact_handoff", "core_boundaries", "document_projection",
                 "native_evidence_human", "pm_records", "session_authorization", "session_auto_evidence",
                 "session_confirmation", "session_flow", "session_inception", "session_native",
                 "session_pm", "session_protected", "session_receipts", "session_recovery", "session_roles",
                 "session_shared_authority", "session_shared_git", "session_workspace", "shared_workspace",
                 "state451", "write_guard"),
        *modules("harness.hosts", "antigravity_dispatch_receipt", "antigravity_native_hook",
                 "antigravity_progress", "bootstrap_routing", "claude_authorization", "claude_candidate_source",
                 "claude_first_install", "claude_progress", "claude_stream", "continuous_intake_capabilities",
                 "runtime_hooks"),
        *modules("harness.integration", "reuse_metrics"),
        *modules("harness.project", "capacity_defaults", "profile_context", "project_discovery",
                 "project_id_initialization"),
        *modules("harness.qa", "native_two_repo_acceptance", "qa_rule_routing", "session_acceptance",
                 "session_delivery"),
        *modules("harness.runtime", "platform_fs", "plugin_resources", "runtime_and_discovery", "selected_skills"),
        *modules("native_config", "task_view", "version_view"),
        *modules("packaging", "codex_mcp_location", "evidence_workflow", "harness_entry",
                 "lifecycle_integration", "runtime_store", "workflow_integration"),
    ),
    ("native-config",): modules(
        "native_config", "native_config", "native_preparation", "native_preferences", "native_inventory",
        "native_config_codecs", "native_config_commands", "native_config_server", "browser_sessions",
        "native_config_mcp", "plugin_console",
    ),
    ("prototype",): (
        *modules("documents", "document_safety"),
        *modules("prototype", "prototype_adapters", "prototype_fingerprints", "prototype_workspace",
                 "prototype_workspace_runtime", "prototype_feedback", "prototype_review", "prototype_live",
                 "prototype_server", "prototype_file_entry", "prototype_compatibility_452"),
    ),
    ("plans",): modules("documents", "plan_and_shallow_docs", "document_relations", "document_links"),
    ("packaging",): modules("packaging", "candidate_delivery", "plugin_source_publication",
                            "remote_install_smoke", "source_freeze", "inflight_upgrade"),
    ("plugin", "packaging"): modules("packaging", "plugin_delivery"),
    ("native-config", "packaging"): modules("packaging", "native_config_packaging",
                                           "plugin_config_launcher", "config_distribution"),
}


def product_groups(parser):
    groups = defaultdict(list, current=["tests.test_validation_runner"])
    for owners, targets in OWNERSHIP.items():
        for owner in (*owners, "current"):
            groups[owner].extend(targets)
    for target, count in Counter(groups["current"]).items():
        if count > 1:
            parser.error("测试模块重复登记：" + target)
    return groups


def make_parser():
    parser = argparse.ArgumentParser(
        description="运行 xy-workflow 和 Native Agent Config 的 unittest 验证，无参数时只显示帮助。",
        epilog=("产品分组：plugin、native-config、prototype、plans、packaging。\n"
                "current：运行上述各组与验证入口自测，用于 PR/push 门禁。\n"
                "full：递归发现 tests 下的 test_*.py 模块，排除 fixtures 夹具树和符号链接。\n"
                "节点：tests.[目录.]test_模块[.测试类[.test_方法]]，允许与组组合。\n"
                "示例：bash scripts/test_workflow.sh --list plugin native-config\n"
                "      bash scripts/test_workflow.sh --list-cases current --shard 1 4\n"
                "历史证据夹具默认随单次运行回收。需保留隔离状态时，设置 AWF_TASK_POOL_STATE_HOME 为已创建的私有物理绝对目录。\n"
                "依赖：Python >= 3.11，原生配置网页 JS 验证需要 Node。"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    listing = parser.add_mutually_exclusive_group()
    listing.add_argument("--list", action="store_true", help="校验后逐行显示实际测试目标，不运行测试")
    listing.add_argument("--list-cases", action="store_true", help="逐行显示分片内完整用例 ID，不运行测试")
    parser.add_argument("--shard", nargs=2, type=int, metavar=("INDEX", "TOTAL"),
                        help="按已验证的目标分片，序号从 1 开始")
    parser.add_argument("selectors", nargs="*", metavar="组或节点")
    return parser


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def discover_modules(parser):
    # 发现范围独立于产品归属。夹具工程本身包含示例测试，不导入其中任何模块。
    root = Path("tests")
    if root.is_symlink():
        return {}
    paths = []
    for directory, children, files in os.walk(root):
        children[:] = [name for name in children if name not in {"fixtures", "__pycache__"}]
        for name in files:
            if not name.startswith("test_") or not name.endswith(".py"):
                continue
            path = Path(directory, name)
            if path.is_symlink() or not path.is_file():
                continue
            if not re.fullmatch(r"test_[A-Za-z0-9_]+", path.stem) or not all(
                    part.isidentifier() for part in path.parent.parts):
                parser.error("测试模块路径无效：" + str(path))
            paths.append(path)
    # 按文件名保持迁移前 full 的运行顺序。同名文件可用限定名选择。
    return {
        ".".join(path.with_suffix("").parts): path.stem
        for path in sorted(paths, key=lambda path: (path.name, path))
    }


def canonical_target(target, available, aliases, parser):
    if not target.startswith("tests.") or not all(part.isidentifier() for part in target.split(".")):
        parser.error("未知测试组或节点：" + target)
    # 只解析已发现的模块或其历史简称，后缀最多为类名和方法名。
    for depth in range(3):
        module_name, *node = target.rsplit(".", depth)
        if module_name in available:
            return (module_name, *node)
        candidates = aliases.get(module_name, ())
        if len(candidates) > 1:
            parser.error("测试模块名称有歧义，请使用限定名：" + module_name)
        if candidates:
            return (candidates[0], *node)
    parser.error("未知测试模块：" + target)


def load_target(target, parser):
    # 只允许真实 TestCase/test 方法，拒绝可调用对象及从其他模块引入的测试类。
    module_name, *node = target
    module = importlib.import_module(module_name)
    loader = unittest.TestLoader()
    if not node:
        suite = loader.loadTestsFromModule(module)
    else:
        case = getattr(module, node[0], None)
        if not (isinstance(case, type) and issubclass(case, unittest.TestCase)
                and case.__module__ == module_name):
            parser.error("未知测试类：" + ".".join(target))
        if len(node) == 2:
            if node[1] not in loader.getTestCaseNames(case):
                parser.error("未知测试方法：" + ".".join(target))
            suite = unittest.TestSuite((case(node[1]),))
        else:
            suite = loader.loadTestsFromTestCase(case)
    # 模块复用夹具不得让外部导入类参与本模块收集；真实用例仍在所属模块执行。
    tests = [case for case in flatten(suite) if case.__class__.__module__ == module_name]
    if not tests:
        parser.error("目标没有可运行测试：" + ".".join(target))
    return tests


def main():
    parser = make_parser()
    args = parser.parse_args()
    if not args.selectors:
        parser.print_help()
        return 0
    variable = "AWF_TASK_POOL_STATE_HOME"
    override = os.environ.get(variable)
    if override is not None:
        try:
            validate_fixture_override(override)
        except ValueError as error:
            parser.error(f"{variable} {error}")
        return run_selected(args, parser)
    # 私有父目录避免将状态根直接放在可能由其他用户共享的系统临时目录下。
    # 在导入测试前设置，测试及其子进程共用状态，只有创建者负责回收。
    with tempfile.TemporaryDirectory(prefix="awf-workflow-tests-") as directory:
        state_home = Path(directory).resolve() / "task-pools"
        state_home.mkdir(mode=0o700)
        os.environ[variable] = str(state_home)
        return run_selected(args, parser)


def validate_fixture_override(value):
    root = Path(value)
    if root.anchor != "/" or str(root) != value or ".." in root.parts:
        raise ValueError("需要物理绝对目录")
    # 使用生产规则所依据的实际账户主目录，按 macOS 的常见路径等价形式排除正式树。
    # 先进行路径比较，无须探测正式状态的存在性。
    comparison = Path(unicodedata.normalize("NFD", value).casefold())
    account_home = pwd.getpwuid(os.getuid()).pw_dir
    protected = Path(unicodedata.normalize("NFD", account_home).casefold()) / ".xy-workflow"
    if comparison.is_relative_to(protected) or protected.is_relative_to(comparison):
        raise ValueError("必须位于实际用户状态树之外")
    if root.is_relative_to(Path.cwd()):
        raise ValueError("必须位于项目之外")
    # 逐层 lstat，不进入符号链接指向的树。生产入口仍对每次打开校验目录权属。
    for component in (*reversed(root.parents), root):
        try:
            info = component.lstat()
        except OSError as error:
            raise ValueError("需要已创建且可访问的目录") from error
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("目录路径不能包含符号链接或非目录组件")
        if component == root and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("需要当前用户所有的私有目录")
        if component == root.parent and (info.st_uid != os.getuid() or info.st_mode & 0o022):
            raise ValueError("需要当前用户所有且不可由其他用户写入的父目录")


def run_selected(args, parser):
    available = discover_modules(parser)
    groups = product_groups(parser)
    if "current" in args.selectors:
        unassigned = available.keys() - set(groups["current"])
        if unassigned:
            parser.error("测试模块未归组：" + "、".join(sorted(unassigned)))
    aliases = defaultdict(list)
    for module_name, basename in available.items():
        aliases["tests." + basename].append(module_name)
        if module_name.startswith("tests.harness."):
            aliases["tests.harness." + basename].append(module_name)

    selectors = []
    for selector in args.selectors:
        if selector == "full":
            selectors.extend(available)
        elif selector in groups:
            missing = set(groups[selector]) - available.keys()
            if missing:
                parser.error("已登记测试模块缺失：" + "、".join(sorted(missing)))
            selectors.extend(groups[selector])
        else:
            selectors.append(selector)
    # 同一节点的限定名与简称先归一为真实模块，再按首次出现的顺序去重。
    targets = dict.fromkeys(canonical_target(target, available, aliases, parser) for target in selectors)
    # 即使某个子节点会被父模块覆盖，也必须先验证用户显式写入的节点。否则
    # “有效模块 + 拼错方法”会被折叠成成功，违反错误参数必须先拒绝的边界。
    resolved = {target: load_target(target, parser) for target in targets}
    plan = [
        target for target in targets
        if not any(target[:length] in targets for length in range(1, len(target)))
    ]
    # 选择器已归一。此时同一个 ID 出现两次是收集错误，分片前就要报告。
    seen = set()
    for target in plan:
        for case in resolved[target]:
            case_id = case.id()
            if case_id in seen:
                parser.error("重复测试 ID：" + case_id)
            seen.add(case_id)
    # 业务模块声明跨模块必测集。分片前查漏，分片内用真实执行结果确认，绝不再次执行。
    required = set()
    if {"current", "full"}.intersection(args.selectors):
        required.update(name for module in available
                        for name in getattr(sys.modules[module], "REQUIRED_CASES", ()))
        if required - seen:
            parser.error("必测用例未收集：" + "、".join(sorted(required - seen)))
    if args.shard:
        index, total = args.shard
        if not 1 <= index <= total <= len(plan):
            parser.error("测试分片须满足 1 <= INDEX <= TOTAL <= 目标数")
        plan = plan[index - 1::total]
    if args.list:
        print("\n".join(".".join(target) for target in plan))
        return 0
    cases = [case for target in plan for case in resolved[target]]
    if args.list_cases:
        print("\n".join(case.id() for case in cases))
        return 0
    # 网页 JS 是当前产品的真实消费者。显式选择它却没有 Node 时必须失败，
    # 避免 unittest 的历史 skip 装饰器让 current 门禁在缺依赖时显示绿色。
    if (any(case.id().startswith("tests.native_config.test_plugin_console.ConsoleJavascriptTest.") for case in cases)
            and shutil.which("node") is None):
        parser.error("原生配置网页 JS 验证需要已有 Node；未执行测试")
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(cases))
    for case, reason in result.skipped:
        print(f"SKIP {case.id()}  {reason}", file=sys.stderr)
    incomplete = required.intersection(
        getattr(case, "test_case", case).id() for case, _ in (*result.skipped, *result.expectedFailures))
    if incomplete:
        print("必测用例未通过：" + "、".join(sorted(incomplete)), file=sys.stderr)
    return 0 if result.wasSuccessful() and not incomplete and result.testsRun == len(cases) else 1


raise SystemExit(main())
PY
