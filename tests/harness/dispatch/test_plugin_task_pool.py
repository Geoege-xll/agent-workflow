"""三宿主离线包的持续接单回归。主会话判断用户意图后，通过真实包内入口操作原记录。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import copy
import hashlib
import http.client
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

from tests.harness.hosts.test_antigravity_progress import system
from lib.runtime.platform_fs import directory_lock
from lib.harness.task_graph.records import record_path
from tests.harness.integration.test_conversation_scope import project_files
from tests.harness.dispatch.test_dispatch_admission import codex_user_role_fixture, plugin_helper
from tests.harness.dispatch.test_task_pool import HISTORICAL_ENGINEERING_SHA, freeze_engineering_source
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.harness.task_graph.test_task_graph_init import ADAPTER, BUILTIN_ENGINEERING, decisions
from tests.harness.task_graph.test_task_graph_records import graph
from tests.harness.task_graph.test_scheduler_boundaries import no_document_change


POOL = "lib/task_pool_cli.py"
GRAPH = "lib/task_graph_cli.py"
ADMISSION = "lib/dispatch_admission_cli.py"
FEEDBACK = "lib/prototype/feedback_cli.py"
PROTOTYPE = "lib/documents/validate_prototype_workspace.py"
WORKTREE = "lib/delivery/worktree_cli.py"
CAPACITY = ("--configured-subagents", "2", "--configured-writers", "2", "--host-available-subagents", "2")


def digest(path):
    return hashlib.sha256(record_path(path).read_bytes()).hexdigest()


def task_in(path):
    value = json.loads(record_path(path).read_bytes())
    return value["task"] if "task" in value else value["tasks"][0]


class PackagedTaskPoolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 各宿主只构建一次，后续命令均从实际解包目录启动。相邻项目没有源码库，
        # 从而能发现白名单未登记、传递依赖漏装或意外依赖开发仓 cwd 的回归。
        temporary = tempfile.TemporaryDirectory(prefix="awf-pool-packages-")
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.plugins = {}
        for host in builder.HOSTS:
            archive = builder.build(PACK, cls.root / "archives", host)
            package = cls.root / host
            package.mkdir()
            builder.unpack_archive(archive, package)
            cls.plugins[host] = package

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.project = self.workspace / "project"
        self.project.mkdir()
        (self.project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        (self.project / "src").mkdir()
        (self.project / "src/fixture.txt").write_text("既有项目内容", encoding="utf-8")
        # 系统 scratch 也放入这一个夹具，以便断言纯讨论没有建立索引或写入其他文件。
        self.env = isolated_environment(self.workspace)
        self.state = self.workspace / "pool-state"
        legacy = self.state / "legacy"
        legacy.mkdir(mode=0o700, parents=True)
        # 同时传入两端变量和旧覆盖值，实体包只能按自身身份定位。源码和 AGY 仍使用旧测试根。
        self.env.update(TMPDIR=str(self.workspace), AWF_TASK_POOL_STATE_HOME=str(legacy),
                        PLUGIN_DATA=str(self.state / "codex"), CLAUDE_PLUGIN_DATA=str(self.state / "claude"))
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        # 进程内夹具使用源码，不能继承外层验证器的实体插件根；各宿主子进程仍从自己的包启动。
        self.enterContext(mock.patch.dict(os.environ, self.env, clear=True))
        self.agy_pm = "antigravity:" + str(uuid4())
        self.pm_ids = {"antigravity": self.agy_pm, "codex": "codex:" + str(uuid4()), "claude": "claude:" + str(uuid4())}
        self.codex_roles = codex_user_role_fixture(self.plugins["codex"], self.workspace / ".codex/agents")

    def data_root(self, host):
        return Path(self.env[{"codex": "PLUGIN_DATA", "claude": "CLAUDE_PLUGIN_DATA"}[host]])

    def stored_record(self, host, path):
        # 源码进程的 record_path 只认识旧测试根。持久原件必须由本端实体包用原定位读取，
        # 不能直接读 scratch 里发布前的副本或按文件名猜测对应的存储槽。
        script = """
import sys
from pathlib import Path
package, project, source = sys.argv[1:]
sys.path.insert(0, package)
from lib.harness.task_graph.records import record_path
print(record_path(Path(source), root=Path(project)))
"""
        result = subprocess.run([sys.executable, "-IB", "-c", script, self.plugins[host], self.project, path],
                                env=self.env, cwd=self.workspace, capture_output=True, text=True, timeout=45)
        self.assertEqual(0, result.returncode, result.stderr)
        return Path(result.stdout.strip())

    def invoke(self, host, helper, *args, value=None, code=0, credential=None, thread=None):
        command = plugin_helper(self.plugins[host], self.project, helper,
                                codex_roles=self.codex_roles if host == "codex" and helper == POOL else None)
        payload = json.dumps(value, ensure_ascii=False) if value is not None else None
        result = subprocess.run(
            [*command, *map(str, args)], cwd=self.workspace,
            env={**self.env, "CODEX_THREAD_ID": thread} if thread else self.env,
            input=credential + "\n" if credential else payload,
            capture_output=True, text=True, timeout=45,
        )
        if credential:
            self.assertFalse(credential in result.stdout + result.stderr, "delivery credential echoed")
        if code is None:
            self.assertIn(result.returncode, (0, 2), result.stdout + result.stderr)
        else:
            self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout if result.returncode == 0 else result.stderr)

    def pool(self, host, command, *args, code=0):
        # 新进程只拿到宿主提供的同一 PM 标识，恢复查询不传上轮记录名或任务 ID。
        return self.invoke(host, POOL, command, "--root", self.project, "--pm-id", self.pm_ids[host],
                           *args, code=code)

    def pool_fixture(self, host, *args, native_root=None, code=0, interrupt_publication=False):
        # 使用实际包的 CLI 及解析器。仅把原生日志和偏好配置根重定向到测试目录，
        # 不改物理包和宿主账户，也不提供生产开关。
        script = """
import sys
from pathlib import Path
plugin, mode, native_root, codex_roles, *args = sys.argv[1:]
sys.path.insert(0, plugin)
from lib.harness.dispatch import host_events, pool_cli
host_events._codex_user_role_directory = lambda: Path(codex_roles)
if mode in {"fixture-preferences", "fixture-interrupted-preparation"}:
    from plugins import dispatch_preferences
    resolve = dispatch_preferences.resolve_preferences
    dispatch_preferences.resolve_preferences = lambda host, agent, project: resolve(
        host, agent, project, home=Path(native_root))
    if mode == "fixture-interrupted-preparation":
        from lib.harness.task_graph import records
        def interrupt_publish(*args, **kwargs):
            raise OSError("fixture interrupted authoritative publication")
        records.publish = interrupt_publish
else:
    host_events.native._codex_sessions = lambda: Path(native_root)
    host_events._claude_projects = lambda: Path(native_root)
raise SystemExit(pool_cli.main(args))
"""
        plugin = self.plugins[host]
        mode = "fixture-native-store"
        env = {**self.env, "AGENT_WORKFLOW_PLUGIN_ROOT": str(plugin)}
        if args[0] == "prepare-writer":
            mode = "fixture-interrupted-preparation" if interrupt_publication else "fixture-preferences"
        elif host == "codex":
            # 首签调用者是这条夹具日志的原 PM，不能继承启动测试的真实宿主线程。
            env["CODEX_THREAD_ID"] = self.pm_ids[host].partition(":")[2]
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", script, str(plugin), mode,
             str(native_root or ""), str(self.codex_roles), *map(str, args)],
            cwd=self.project, capture_output=True, text=True, timeout=45,
            env=env,
        )
        self.assertEqual(code, result.returncode, result.stderr)
        self.assertFalse(result.stdout if code else result.stderr)
        return json.loads(result.stdout if code == 0 else result.stderr)

    def register(self, host, request, title, *, light=False, owned=None, pending_registration=False, runnable=False):
        # 普通 Full 图与通过正式导出入口产生的 Light 单包。
        # 两种原件的 task ID 故意相同，只有标题、请求及实际文件能定位这一次操作。
        path = self.project / (request + ".json")
        if runnable:
            from tests.harness.dispatch.test_writer_qa_handoff import writer_graph

            # 验证执行会复核工程规范的真实字节。保留当前单 Writer 场景，不在此处预置 QA。
            value, _ = writer_graph(self.project)
            value["tasks"] = value["tasks"][:1]
            owned = f"src/{request}.sh"
            value["tasks"][0]["verification_commands"] = ["bash " + shlex.quote(owned)]
        else:
            value = graph()
        value.update(request_id=request, active_paths=[], active_semantic_locks=[])
        task = value["tasks"][0]
        owned = owned or ("src/" + request + ".txt")
        task.update(request_id=request, goal=title, owned_paths=[owned], semantic_locks=[Path(owned).stem])
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = [owned]
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        if light:
            pack = self.invoke(host, GRAPH, "task", "--input", path, "--task-id", task["id"])
            pack["task"]["workflow_level"] = "Light"
            path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
        original = path.read_bytes()
        if not pending_registration:
            self.pool(host, "register", "--record", path, "--expect-sha256", digest(path), "--title", title)
        self.assertEqual(original, path.read_bytes())
        return path

    def locate(self, host, title):
        view = self.pool(host, "view", "--query", title)
        self.assertEqual([], view["errors"])
        self.assertEqual(1, len(view["tasks"]), view)
        return view["tasks"][0]

    def claim(self, host, row, *, code=0):
        target = ("--record", row["record"], "--request-id", row["request_id"], "--task-id", row["task_id"],
                  "--expect-sha256", row["sha256"], *CAPACITY)
        return self.pool(host, "claim", *target, code=code)

    def creation(self, host, claim, role, *, refusal=False, code=0, native_options=None, marker=None,
                 startup_acknowledgment=None, startup_role=None, child_workspace=None):
        pm = self.pm_ids[host]
        fields = ("--root", self.project, "--pm-id", pm, "--claim-sha256", claim["previous_sha256"],
                  *(item for key, value in claim["target"].items() for item in ("--" + key.replace("_", "-"), value)))
        if marker is None:
            pending = self.invoke(host, POOL, "host-event", "creation", *fields)
            self.assertEqual("waiting", pending["status"], pending)
            marker = pending["dispatch_marker"]
            if host == "codex":
                native_options = {"task_name": pending["fallback_task_name"], **(native_options or {})}
                if not refusal:
                    startup_acknowledgment = startup_acknowledgment or pending["startup_acknowledgment"]
        account_store = self.workspace / (host + "-native")
        log, rows = self.creation_log(host, account_store, pm.split(":", 1)[1], marker, role, refusal, native_options)
        if startup_acknowledgment is not None:
            from tests.harness.dispatch.test_host_events import codex_startup_fixture

            name = json.loads(rows[1]["payload"]["arguments"])["task_name"]
            _, activity = codex_startup_fixture(log.parent, owner=pm.split(":", 1)[1], workspace=child_workspace or self.project,
                                                agent="/root/" + name, acknowledgment=startup_acknowledgment,
                                                role=startup_role or role)
            rows.insert(2, activity)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        evidence = ("--native-parent-log", log, "--native-call-id", "call_fixture")
        return self.pool_fixture(host, "host-event", "creation", *fields, *evidence,
                                 *(["--definitely-not-created", *CAPACITY] if refusal else []),
                                 native_root=account_store, code=code)

    def creation_log(self, host, account_store, owner, marker, role, refusal, native_options=None):
        native_options = native_options or {}
        if host == "codex":
            log = account_store / "2026/12/05" / f"rollout-2026-12-05T13-00-00-{owner}.jsonl"
            args = {"task_name": "missing_proof_" + marker, "fork_turns": "none", "agent_type": role, "message": "opaque fixture",
                    **native_options}
            output = f"unknown agent_type '{role}'" if refusal else json.dumps(
                {"task_name": "/root/" + args["task_name"]})
            return log, [
                {"type": "session_meta", "payload": {"id": owner, "cwd": str(self.project)}},
                {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                 "name": "spawn_agent", "call_id": "call_fixture", "arguments": json.dumps(args)}},
                {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "call_fixture",
                 "output": output}},
            ]
        log = account_store / "fixture-project" / (owner + ".jsonl")
        role = "xy-workflow:" + role
        common = {"sessionId": owner, "cwd": str(self.project), "isSidechain": False}
        assistant = str(uuid4())
        tool = {"type": "tool_use", "name": "Agent", "id": "call_fixture",
                "input": {"description": marker, "subagent_type": role, "prompt": "opaque fixture",
                          **native_options}}
        output = (f"Error: Agent type '{role}' not found. Available agents: general-purpose" if refusal else
                  {"status": "async_launched", "agentId": "agent-" + marker, "description": marker})
        return log, [{**common, "type": "assistant", "uuid": assistant, "message": {"content": [tool]}},
                     {**common, "type": "user", "parentUuid": assistant, "sourceToolAssistantUUID": assistant,
                      "message": {"content": [{"type": "tool_result", "tool_use_id": "call_fixture", "is_error": refusal}]},
                      "toolUseResult": output}]

    def update(self, host, row, operation, *, expected=None, code=0):
        return self.invoke(host, GRAPH, "update", "--input", row["record"], "--expect-sha256",
                           expected or row["sha256"], "--patch", "-", code=code,
                           value={"tasks": {row["task_id"]: operation}})

    def writer_call(self, creation, credential, action, *options):
        # 原 PM 换发、确认，绑定的子线程取包、验证。Codex 使用原命令，Claude 保持私有输入。
        host = creation["agent_ref"]["host"]
        target = creation["target"]
        pm = self.pm_ids[host]
        thread = None
        if host == "codex":
            thread = (creation["native_creation_evidence"]["startup"]["thread_id"]
                      if action in {"task-read", "run-verification", "read-standards"} else pm.partition(":")[2])
            if action == "task-read":
                command = credential or creation["delivery_command"]
                result = subprocess.run(shlex.split(command), cwd=self.workspace, text=True,
                                        env={**self.env, "CODEX_THREAD_ID": thread}, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=45)
                self.assertEqual(0, result.returncode, result.stderr)
                return json.loads(result.stdout)
            credential = None
        helper = "lib/delivery/qa_handoff_cli.py" if action in {"run-verification", "read-standards"} else POOL
        root = () if helper != POOL else ("--root", self.project)
        return self.invoke(host, helper, action, *root, "--pm-id", pm, "--agent-id", creation["agent_ref"]["agent_id"],
                           "--request-id", target["request_id"], "--task-id", target["task_id"], *options,
                           credential=credential, thread=thread)

    def verify_writer(self, creation, credential, accepted):
        task = accepted["task_pack"]["task"]
        reading = self.writer_call(creation, credential, "read-standards")
        if accepted["task_pack"]["standards_contract"]["index_fingerprint"] is None:
            self.assertEqual({"status": "no_project_index"}, reading)
        else:
            self.assertIn("sha256", reading)
        owned, = task["owned_paths"]
        command, = task["verification_commands"]
        (self.project / owned).write_text("printf 'delivered fixture\\n'\n", encoding="utf-8")
        run = self.writer_call(creation, credential, "run-verification", "--check-command", command,
                               "--changed-path", owned)
        self.assertEqual(("passed", 0), (run["status"], run["exit_code"]), run)
        from tests.harness.qa.acceptance_fixtures import self_check
        verification = run["writer_verification"]
        verification["self_review"] = self_check(accepted["task_pack"], verification)
        self.assertEqual(accepted["pack_sha256"], verification["task_pack"]["sha256"])
        self.assertEqual(run["evidence"], verification["checks"][0]["run_evidence"])
        proof = Path(run["evidence"]["path"]).with_name("writer-verification.json")
        proof.write_text(json.dumps(verification), encoding="utf-8")
        return proof, "## Build-verify\nWriter verification SHA-256: " + digest(proof)

    def publish_writer(self, creation, proof, message):
        host = creation["agent_ref"]["host"]
        target = creation["target"]
        original = Path(target["record"])
        native = ()
        if host == "codex":
            # 在原首签子线程的夹具日志追加本次结果，保留首轮原始字节和线程身份。
            log = Path(creation["native_creation_evidence"]["startup"]["source"])
            turn = str(uuid4())
            rows = [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}},
                {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                                                       "content": [{"type": "output_text", "text": message}]}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn,
                                                   "last_agent_message": message}},
            ]
            with log.open("a", encoding="utf-8") as stream:
                stream.writelines(json.dumps(item) + "\n" for item in rows)
            native = ("--codex-rollout", log)
        result = self.pool_fixture(host, "writer-to-qa", "--root", self.project, "--pm-id", self.pm_ids[host],
                                   "--record", original, "--request-id", target["request_id"], "--task-id", target["task_id"],
                                   "--expect-sha256", digest(original), "--verification", proof,
                                   "--verification-sha256", digest(proof), *native, native_root=self.workspace / (host + "-native"))
        self.assertTrue(result["writer"].get("registered"), result)
        self.assertEqual({"path": str(proof), "sha256": digest(proof)}, result["writer"]["evidence"])
        self.assertEqual(("BUILD_VERIFIED", digest(original)), (task_in(original)["state"], result["record_sha256"]))

    def prepare_writer_flags(self, host, record, *, selector=None, source_sha=None, access="available",
                             expected=None, capacity=CAPACITY):
        task = task_in(record)
        selector = selector or ("xy-backend" if host == "codex" else "xy-workflow:xy-backend")
        package = self.plugins[host]
        flags = ("--root", self.project, "--pm-id", self.pm_ids[host], "--record", record,
                 "--request-id", task["request_id"], "--task-id", task["id"],
                 "--expect-sha256", expected or digest(record), "--role", task["role"],
                 "--selector", selector, "--sources-sha256", source_sha or digest(package / "sources.json"),
                 "--native-access", access, *capacity)
        if host == "codex" and selector != "default":
            flags += ("--role-definition", self.codex_roles / f"{task['role']}.toml")
        return flags

    def prepare_writer(self, host, flags, *options, code=0):
        if host == "codex":
            return self.pool_fixture(host, "prepare-writer", *flags, *options, code=code, native_root=self.workspace)
        return self.invoke(host, POOL, "prepare-writer", *flags, *options, code=code)

    def test_prepare_writer_projects_current_pack_recovers_and_binds_both_hosts(self):
        from native_config.preference_contract import empty_document

        for host, effort in (("codex", "reasoning_effort"), ("claude", "effort")):
            with self.subTest(host=host):
                self.pm_ids[host] = host + ":" + str(uuid4())
                original = self.register(host, host + "-prepare", "Prepare " + host, light=host == "claude",
                                         pending_registration=True)
                sha_before = digest(original)
                config = self.workspace / ".codex" if host == "codex" else Path(self.env["CLAUDE_CONFIG_DIR"])
                preferences = config / "native-agent-config/dispatch-preferences.json"
                preferences.parent.mkdir(parents=True, exist_ok=True)
                model = "gpt-6-sol" if host == "codex" else "sonnet"
                preference = empty_document(host)
                preference["defaults"] = {"model": model, "effort": "high"}
                preferences.write_text(json.dumps(preference), encoding="utf-8")
                flags = self.prepare_writer_flags(host, original)
                supported = ("--native-field", "model", "--native-field", effort)
                if host == "claude":
                    supported += ("--claude-version", "2.1.292")
                before = self.prepare_writer(host, flags, "--register", code=2)
                self.assertIn("lacks configured model support", before["reason"])
                self.assertEqual(sha_before, digest(original))

                if host == "claude":
                    # 两个进程持相同初始 SHA。只有实得领取者可以发首次原生调用。
                    with ThreadPoolExecutor(max_workers=2) as workers:
                        results = [workers.submit(self.prepare_writer, host, flags, "--register", *supported, code=None)
                                   for _ in range(2)]
                        left, right = sorted((item.result() for item in results), key=lambda item: item["status"])
                    self.assertEqual(("blocked", "prepared"), (left["status"], right["status"]))
                    self.assertNotIn("native_arguments", left)
                    prepared = right
                else:
                    prepared = self.prepare_writer(host, flags, "--register", *supported)
                self.assertEqual(("prepared", sha_before, digest(original), "invoke_native_once"),
                                 (prepared["status"], prepared["claim_sha256"], prepared["record_sha256"],
                                  prepared["next_action"]))
                pack = Path(prepared["task_pack"]["path"])
                self.assertEqual(prepared["task_pack"]["sha256"], digest(pack))
                target = prepared["target"]
                target_flags = ("--record", original, "--request-id", target["request_id"],
                                "--task-id", target["task_id"])
                selector = ("--task-id", target["task_id"]) if host == "codex" else ()
                exported = self.invoke(host, GRAPH, "task", "--input", original, *selector)
                self.assertEqual(exported, json.loads(pack.read_bytes()))
                self.assertNotIn("agent_ref", exported["task"])
                native_arguments = {"model": model, effort: "high"}
                marker = prepared["dispatch_marker"]
                startup = {}
                acknowledgment = None
                if host == "codex":
                    name = exported["task"]["agent_alias"].replace("-", "_")
                    native_arguments.update(task_name=name, fork_turns="none", agent_type="xy-backend")
                    acknowledgment = prepared["startup_acknowledgment"]
                    self.assertEqual(f"## Native startup\nCodex startup claim: {marker}", acknowledgment)
                    message = prepared["native_arguments"]["message"]
                    self.assertEqual(acknowledgment, message.partition("\n")[2])
                    self.assertIn("No tools", message)
                    self.assertIn("Wait for durable binding", message)
                    self.assertNotIn(str(pack), message)
                    native_arguments["message"] = message
                    self.assertEqual(f"{name}_{marker}", prepared["fallback_task_name"])
                    startup = {"task_name": name, "message": "gAAAAABFixtureCiphertext"}
                else:
                    native_arguments.update(description=marker, subagent_type="xy-workflow:xy-backend",
                                            prompt="Reply exactly READY. No tools, commentary or other action. Wait for durable binding.")
                    armed = self.pool(host, "arm-claude-observation", *target_flags,
                                      "--expect-sha256", prepared["record_sha256"])
                self.assertEqual(native_arguments, prepared["native_arguments"])
                original_claim = self.pool(host, "claim-receipt", *target_flags)
                waiting = self.invoke(host, POOL, "host-event", "creation", "--root", self.project,
                                      "--pm-id", self.pm_ids[host], *target_flags, "--claim-sha256", sha_before)
                self.assertEqual(("waiting", marker), (waiting["status"], waiting["dispatch_marker"]))
                if host == "codex":
                    self.assertEqual(prepared["native_arguments"], waiting["native_arguments"])
                    for field in ("fallback_task_name", "startup_acknowledgment"):
                        self.assertEqual(prepared[field], waiting[field])

                unrelated_replay = self.prepare_writer(host, flags, *supported, code=2)
                self.assertIn("fingerprint changed", unrelated_replay["reason"])
                # 模拟领取后部分材料丢失。恢复旧领取只重建相同包，要求先查原生调用。
                pack.unlink()
                recovered = self.prepare_writer(host, flags, "--recover", *supported)
                self.assertEqual({**prepared, "next_action": "verify_original_native_call"}, recovered)
                self.assertEqual(prepared["task_pack"]["sha256"], digest(pack))
                self.assertEqual(original_claim, self.pool(host, "claim-receipt", *target_flags))
                if host == "claude":
                    self.assertEqual(armed, self.pool(host, "arm-claude-observation", *target_flags,
                                                     "--expect-sha256", prepared["record_sha256"]))
                pack_body = pack.read_bytes()
                pack.write_text("{}", encoding="utf-8")
                tampered = self.prepare_writer(host, flags, "--recover", *supported, code=2)
                self.assertIn("existing pre-bind pack differs", tampered["reason"])
                self.assertEqual("{}", pack.read_text(encoding="utf-8"))
                self.assertEqual(prepared["record_sha256"], digest(original))
                pack.write_bytes(pack_body)

                bad = self.creation(host, original_claim, "xy-backend", native_options={**startup, "model": model}, code=2)
                self.assertEqual("blocked", bad["status"])
                self.assertIn("prepared Writer arguments", bad["reason"])
                self.assertNotIn("agent_ref", task_in(original))

                # 保留已发布原领取，模拟证明单独丢失及改坏。使用最初已获的标记观察同一原生调用。
                proof_sha = original_claim["dispatch_marker"].removeprefix(
                    "codex-startup-ack-v1:writer:" if host == "codex" else "writer-preparation-v1:")
                proof, = self.state.rglob(f"writer-preparation-{proof_sha}.json")
                proof_body = proof.read_bytes()
                self.assertEqual(proof_sha, digest(proof))
                proof.unlink()
                expected_block = "original Writer preparation proof is missing or its pinned SHA-256 changed"
                missing = self.creation(host, original_claim, "xy-backend", marker=marker, code=2,
                                        native_options={"model": model})
                self.assertEqual(("blocked", expected_block), (missing["status"], missing["reason"]))
                release = self.creation(host, original_claim, "xy-backend", marker=marker, refusal=True,
                                        native_options={"model": model, effort: "high"})
                self.assertEqual(("blocked", expected_block), (release["status"], release["reason"]))
                self.assertEqual(prepared["record_sha256"], digest(original))
                self.assertEqual(original_claim, self.pool(host, "claim-receipt", *target_flags))
                self.assertEqual(expected_block, self.prepare_writer(host, flags, "--recover", *supported, code=2)["reason"])

                changed_proof = json.loads(proof_body)
                del changed_proof["launch"]["native_arguments"][effort]
                proof.write_text(json.dumps(changed_proof, sort_keys=True, ensure_ascii=False), encoding="utf-8")
                proof.chmod(0o600)
                damaged = self.creation(host, original_claim, "xy-backend", marker=marker, code=2,
                                        native_options={"model": model})
                self.assertEqual(("blocked", expected_block), (damaged["status"], damaged["reason"]))
                self.assertEqual(prepared["record_sha256"], digest(original))

                proof.write_bytes(proof_body)
                bound = self.creation(host, original_claim, "xy-backend",
                                      native_options={**startup, "model": model, effort: "high"},
                                      startup_acknowledgment=acknowledgment)
                self.assertEqual("bound", bound["status"])
                if host == "codex":
                    self.assertEqual({"host": "codex", "agent_id": "/root/" + name}, bound["agent_ref"])
                    self.assertIn("startup", bound["native_creation_evidence"])
                already_bound = self.prepare_writer(host, flags, "--recover", *supported)
                self.assertEqual(("bound", bound["agent_ref"], digest(original)),
                                 (already_bound["status"], already_bound["agent_ref"], already_bound["record_sha256"]))
                self.assertNotIn("native_arguments", already_bound)
                preferences.unlink()

    def test_interrupted_writer_preparation_requires_the_published_claim_and_leaves_stepwise_available(self):
        host = "codex"
        self.pm_ids[host] = "codex:" + str(uuid4())
        original = self.register(host, "prepare-before-cas", "Interrupt Writer preparation")
        row = self.locate(host, "Interrupt Writer preparation")
        flags = self.prepare_writer_flags(host, original)
        failed = self.pool_fixture(host, "prepare-writer", *flags, native_root=self.workspace,
                                   interrupt_publication=True, code=2)
        self.assertIn("fixture interrupted authoritative publication", failed["reason"])
        self.assertNotIn("native_arguments", failed)
        self.assertEqual(row["sha256"], digest(original))
        index, = self.state.rglob("index.json")
        retained = json.loads(index.read_bytes())["records"][str(original)]["claims"][row["task_id"]]
        proof_sha = retained["dispatch_marker"].removeprefix("codex-startup-ack-v1:writer:")
        self.assertEqual(proof_sha, digest(index.with_name(f"writer-preparation-{proof_sha}.json")))

        target_flags = ("--record", original, "--request-id", row["request_id"], "--task-id", row["task_id"])
        blocked = self.invoke(host, POOL, "host-event", "creation", "--root", self.project,
                              "--pm-id", self.pm_ids[host], *target_flags, "--claim-sha256", row["sha256"])
        self.assertEqual("blocked", blocked["status"])
        self.assertIn("published original claim", blocked["reason"])
        self.assertNotIn("dispatch_marker", blocked)
        self.assertEqual(row["sha256"], digest(original))

        self.assertEqual("prepared", self.prepare_writer(host, flags)["status"])
        prepared = self.pool(host, "claim-receipt", *target_flags)
        self.assertEqual(retained, prepared)
        self.assertEqual("released", self.creation(host, prepared, "xy-backend", refusal=True)["status"])

        row = self.locate(host, "Interrupt Writer preparation")
        stepwise = self.claim(host, row)
        self.assertEqual("codex-startup-ack-v1", stepwise["dispatch_marker"])
        self.assertEqual(stepwise, self.pool(host, "claim-receipt", *target_flags))
        self.assertEqual("bound", self.creation(host, stepwise, "xy-backend")["status"])

    def test_prepare_writer_checks_source_role_permissions_and_admission_before_claim(self):
        from lib.harness.task_graph.solution_confirmation import decision_gates

        host = "codex"
        record = self.register(host, "prepare-guards", "Prepare guards", pending_registration=True)
        before = record.read_bytes()
        for flags, reason in (
            (self.prepare_writer_flags(host, record, access="denied"), "creation access: denied"),
            (self.prepare_writer_flags(host, record, source_sha="f" * 64), "package source SHA"),
            (self.prepare_writer_flags(host, record, selector="xy-web"), "observed named definition"),
        ):
            rejected = self.prepare_writer(host, flags, "--register", code=2)
            self.assertIn(reason, rejected["reason"])
            self.assertEqual("preflight", rejected["phase"])
            self.assertFalse(self.pool(host, "view")["registered_records"])
            self.assertEqual(before, record.read_bytes())

        flags = self.prepare_writer_flags(host, record)
        definition = Path(flags[-1])
        definition.write_text('name = "xy-backend"\n', encoding="utf-8")
        stale = self.prepare_writer(host, flags, "--register", code=2)
        self.assertEqual("codex_role_definition_mismatch", stale["reason"])
        self.assertFalse(self.pool(host, "view")["registered_records"])
        definition.write_bytes((self.plugins[host] / "native-agent-templates/codex/xy-backend.toml").read_bytes())
        generic = self.prepare_writer_flags(host, record, selector="default")
        rejected = self.prepare_writer(host, generic, "--register", code=2)
        self.assertIn("named definition from the user role directory", rejected["reason"])
        self.assertFalse(self.pool(host, "view")["registered_records"])

        decision = {"id": "refund", "content": "Refund the original payment method."}
        value = json.loads(before)
        task = value["tasks"][0]
        task["solution_decisions"] = [decision]
        task["gates"].extend(decision_gates(task).values())
        record.write_text(json.dumps(value), encoding="utf-8")
        pending = record.read_bytes()
        named = self.prepare_writer_flags(host, record)
        unapproved = self.prepare_writer(host, named, "--register", code=2)
        self.assertIn("current approvals before registration", unapproved["reason"])
        self.assertFalse(self.pool(host, "view")["registered_records"])
        self.assertEqual(pending, record.read_bytes())
        approval = {"request_id": task["request_id"], "task_id": task["id"], **decision}
        self.invoke(host, GRAPH, "update", "--input", record, "--expect-sha256", digest(record),
                    "--patch", "-", value={"approve_solutions": [approval]})
        approved = record.read_bytes()

        capacity = (*CAPACITY[:-1], "0")
        named = self.prepare_writer_flags(host, record, capacity=capacity)
        parked = self.prepare_writer(host, named, "--register", code=2)
        self.assertIn("thread_capacity", parked["admission_reasons"])
        self.assertEqual(0, self.pool(host, "view", *CAPACITY)["admission"]["unbound_claims"])
        self.assertEqual(approved, record.read_bytes())
        named = self.prepare_writer_flags(host, record)
        prepared = self.prepare_writer(host, named)
        self.assertEqual("xy-backend", prepared["native_arguments"]["agent_type"])
        self.assertTrue(any(gate.startswith("solution_approved:refund@")
                            for gate in json.loads(Path(prepared["task_pack"]["path"]).read_bytes())["approved_gates"]))

    def test_codex_project_definition_cannot_claim_or_replace_a_user_role(self):
        host = "codex"
        original = self.register(host, "role-scope", "User-level role", pending_registration=True)
        initial = original.read_bytes()
        flags = self.prepare_writer_flags(host, original)
        shadow = self.project / ".codex/agents/old-filename.toml"
        shadow.parent.mkdir(parents=True)
        shadow.write_bytes((self.codex_roles / "xy-backend.toml").read_bytes())
        outside = self.prepare_writer(host, (*flags[:-1], shadow), "--register", code=2)
        self.assertEqual(("preflight", "codex_role_requires_user_definition"),
                         (outside["phase"], outside["reason"]))
        for action in ("prepare", "claim"):
            if action == "prepare":
                result = self.prepare_writer(host, flags, "--register", code=2)
                issue = result["reason"]
            else:
                task = task_in(original)
                result = self.pool(host, "claim", "--register", "--record", original,
                                   "--expect-sha256", digest(original), "--task-id", task["id"],
                                   "--request-id", task["request_id"], *CAPACITY, code=2)
                issue = result["error"]
            self.assertIn(str(shadow), issue)
            self.assertEqual(0, self.pool(host, "view", *CAPACITY)["admission"]["unbound_claims"])
            self.assertEqual(initial, original.read_bytes())

        retained = self.project / ".codex/retained-project-role.toml"
        shadow.rename(retained)
        config = self.project / ".codex/config.toml"
        config.write_text('[agents.xy-backend]\nconfig_file = "retained.toml"\n', encoding="utf-8")
        self.assertIn(str(config), self.prepare_writer(host, flags, code=2)["reason"])
        config.write_text('[agents.old_backend]\nconfig_file = "retained-project-role.toml"\n', encoding="utf-8")
        issue = self.prepare_writer(host, flags, code=2)["reason"]
        self.assertIn(str(config), issue)
        self.assertIn(str(retained), issue)
        retained.write_bytes(retained.read_bytes().replace(b'name = "xy-backend"', b'name = "custom-backend"'))

        user = self.codex_roles / "xy-backend.toml"
        user.rename(self.workspace / "retained-user-role.toml")
        self.assertEqual("codex_role_definition_mismatch", self.prepare_writer(host, flags, code=2)["reason"])
        (self.workspace / "retained-user-role.toml").rename(user)
        duplicate = self.codex_roles / "superseded-user-role.toml"
        duplicate.write_bytes(user.read_bytes())
        self.assertIn(str(duplicate), self.prepare_writer(host, flags, code=2)["reason"])
        duplicate.write_bytes(user.read_bytes().replace(b'name = "xy-backend"', b'name = " xy-backend "'))
        self.assertIn(str(duplicate), self.prepare_writer(host, flags, code=2)["reason"])
        user_config = self.codex_roles.parent / "config.toml"
        duplicate.rename(user_config.parent / "retained-duplicate-user-role.toml")
        user_config.write_text('[agents.xy-backend]\nconfig_file = "retained-duplicate-user-role.toml"\n',
                               encoding="utf-8")
        self.assertIn(str(user_config), self.prepare_writer(host, flags, code=2)["reason"])
        user_config.write_text('[agents.old_backend]\nconfig_file = "retained-duplicate-user-role.toml"\n',
                               encoding="utf-8")
        issue = self.prepare_writer(host, flags, code=2)["reason"]
        self.assertIn(str(user_config), issue)
        self.assertIn("retained-duplicate-user-role.toml", issue)
        user_config.rename(self.workspace / "retained-user-config.toml")
        prepared = self.prepare_writer(host, flags)
        self.assertEqual("xy-backend", prepared["native_arguments"]["agent_type"])
        self.assertEqual(1, self.pool(host, "view", *CAPACITY)["admission"]["unbound_claims"])

    def test_codex_binding_rechecks_a_role_added_to_the_claimed_worktree(self):
        from lib.delivery.worktree_cli import git, head

        host = "codex"
        self.pm_ids[host] = host + ":" + str(uuid4())
        git(self.project, "init", "-q", "-b", "main")
        git(self.project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-qm", "role scope fixture")
        base = head(self.project)
        worktree = self.workspace / "writer-worktree"
        git(self.project, "worktree", "add", "--detach", "-q", str(worktree), base)
        integration = self.workspace / "integration-worktree"
        git(self.project, "worktree", "add", "--detach", "-q", str(integration), base)
        original = self.register(host, "worktree-role", "Worktree role", pending_registration=True)
        graph_value = json.loads(original.read_bytes())
        graph_value["tasks"][0]["execution_workspace"] = {
            "root": str(worktree), "base_revision": base, "head_revision": None,
        }
        graph_value["worktree_integrations"] = {"worktree-role": {
            "root": str(integration), "target_branch": "main", "target_base": base,
            "head_revision": None, "verification": [],
        }}
        original.write_text(json.dumps(graph_value))
        self.pool(host, "register", "--record", original, "--expect-sha256", digest(original))
        claim = self.claim(host, self.locate(host, "Worktree role"))
        original_sha = digest(original)
        shadow = worktree / ".codex/agents/xy-backend.toml"
        shadow.parent.mkdir(parents=True)
        shadow.write_bytes((self.codex_roles / "xy-backend.toml").read_bytes())
        blocked = self.creation(host, claim, "xy-backend", child_workspace=worktree, code=2)
        self.assertEqual("blocked", blocked["status"])
        self.assertIn(str(shadow), blocked["reason"])
        self.assertEqual(original_sha, digest(original))
        retained = worktree / ".codex/retained-worktree-role.toml"
        shadow.rename(retained)
        config = retained.parent / "config.toml"
        config.write_text('[agents.old_backend]\nconfig_file = "retained-worktree-role.toml"\n', encoding="utf-8")
        blocked = self.creation(host, claim, "xy-backend", child_workspace=worktree, code=2)
        self.assertEqual("blocked", blocked["status"])
        self.assertIn(str(config), blocked["reason"])
        self.assertEqual(original_sha, digest(original))
        config.rename(self.workspace / "retained-worktree-config.toml")
        self.assertEqual("bound", self.creation(host, claim, "xy-backend", child_workspace=worktree)["status"])

    def test_codex_default_binds_only_an_explicit_general_task_and_native_selector(self):
        host = "codex"
        for task_type, light in (("read_only", True), ("evidence", False)):
            with self.subTest(task_type=task_type, light=light):
                self.pm_ids[host] = host + ":" + str(uuid4())
                request = f"default-{task_type}"
                original = self.register(host, request, request, light=light, pending_registration=True)
                graph_value = json.loads(original.read_bytes())
                task = graph_value["task"] if light else graph_value["tasks"][0]
                task.pop("controlled_document_projection", None)
                task.update(role="default", task_type=task_type, verification_commands=[])
                original.write_text(json.dumps(graph_value), encoding="utf-8")
                self.pool(host, "register", "--record", original, "--expect-sha256", digest(original))
                row = self.locate(host, request)

                shadow = self.project / ".codex/agents/old-default.toml"
                shadow.parent.mkdir(parents=True, exist_ok=True)
                shadow.write_text('name = " default "\n', encoding="utf-8")
                self.assertIn(str(shadow), self.claim(host, row, code=2)["error"])
                self.assertEqual(0, self.pool(host, "view", *CAPACITY)["admission"]["unbound_claims"])
                self.assertEqual(row["sha256"], digest(original))
                shadow.rename(self.workspace / f"retained-{request}.toml")

                claim = self.claim(host, row)
                initial = digest(original)
                waiting = self.invoke(host, POOL, "host-event", "creation", "--root", self.project,
                                      "--pm-id", self.pm_ids[host], "--record", original,
                                      "--request-id", request, "--task-id", row["task_id"],
                                      "--claim-sha256", claim["previous_sha256"])
                message = waiting["native_arguments"]["message"]
                self.assertTrue(message.endswith("\n" + waiting["startup_acknowledgment"]))
                self.assertEqual({"agent_type": "default", "fork_turns": "none", "task_name": "fixture_api",
                                  "message": message},
                                 waiting["native_arguments"])
                implicit = self.creation(host, claim, "default", native_options={"agent_type": None}, code=2)
                self.assertEqual("blocked", implicit["status"])
                self.assertIn("explicit", implicit["reason"])
                wrong = self.creation(host, claim, "xy-backend", code=2)
                self.assertEqual("blocked", wrong["status"])
                self.assertIn("different role", wrong["reason"])
                wrong_refusal = self.creation(host, claim, "xy-backend", refusal=True)
                self.assertEqual("blocked", wrong_refusal["status"])
                self.assertIn("different role", wrong_refusal["reason"])
                wrong_child = self.creation(host, claim, "default", native_options={"task_name": "fixture_api"}, code=2,
                                            startup_acknowledgment=waiting["startup_acknowledgment"], startup_role="xy-backend")
                self.assertEqual("blocked", wrong_child["status"])
                self.assertIn("startup child used a different native role", wrong_child["reason"])
                self.assertEqual(initial, digest(original))

                user_config = self.codex_roles.parent / "config.toml"
                user_config.write_text('[agents.default]\ndescription = "Old override"\n', encoding="utf-8")
                blocked = self.creation(host, claim, "default", code=2)
                self.assertEqual("blocked", blocked["status"])
                self.assertIn(f"codex_user_role_conflict: {user_config}", blocked["reason"])
                self.assertNotIn("agent_ref", task_in(original))
                self.assertEqual(1, self.pool(host, "view", *CAPACITY)["admission"]["unbound_claims"])
                user_config.rename(self.workspace / f"retained-{request}-config.toml")
                bound = self.creation(host, claim, "default")
                self.assertEqual("bound", bound["status"])
                reference = bound["agent_ref"]
                self.assertEqual(reference, task_in(original)["agent_ref"])
                self.assertNotIn("delivery_credential", bound.keys())
                received = self.writer_call(bound, None, "task-read")
                self.assertEqual(("verified", "default", reference),
                                 (received["status"], received["role"], received["agent_ref"]))

                accepted = self.workspace / f"accepted-{request}.json"
                selector = () if light else ("--task-id", row["task_id"])
                self.invoke(host, GRAPH, "task", "--input", original, *selector, "--output", accepted,
                            "--expect-sha256", "missing")
                exported = task_in(accepted)
                self.assertEqual(("default", reference), (exported["role"], exported["agent_ref"]))
                self.assertNotIn("native_creation_host", exported)
                pack_sha = digest(accepted)
                result = self.workspace / f"result-{request}.log"
                result.write_text("Synthetic completion fixture for the bound default task\n", encoding="utf-8")
                evidence = {"path": str(result), "sha256": digest(result)}
                settlement = {"schema_version": 1, "agent_ref": reference, "verification": [],
                              "task_pack": {"path": str(accepted), "sha256": pack_sha},
                              "completion": {"state": "completed", "agent_ref": reference,
                                             "task_pack_sha256": pack_sha, "evidence": evidence},
                              "result": {"task_pack_sha256": pack_sha, "evidence": [evidence]}}
                outcome = self.update(host, row, {"settle": settlement}, expected=bound["sha256"])
                self.assertTrue(outcome["updated"])
                self.assertEqual("RESULT_VERIFIED", task_in(original)["state"])
                self.assertEqual(0, self.pool(host, "view", *CAPACITY)["admission"]["active_subagents"])

    def test_default_cannot_replace_a_specialty_or_use_another_host(self):
        cases = (("codex", "writer", None), ("codex", "qa", None),
                 ("codex", "read_only", ["ui", "accessibility"]), ("claude", "evidence", None))
        for host, task_type, surfaces in cases:
            with self.subTest(host=host, task_type=task_type, surfaces=surfaces):
                request = f"invalid-default-{task_type}"
                original = self.register(host, request, request, pending_registration=True)
                graph_value = json.loads(original.read_bytes())
                task = graph_value["tasks"][0]
                if task_type != "writer":
                    task.pop("controlled_document_projection", None)
                task.update(role="default", task_type=task_type)
                if surfaces is not None:
                    task["audit_surfaces"] = surfaces
                original.write_text(json.dumps(graph_value), encoding="utf-8")
                arguments = ("--record", original, "--expect-sha256", digest(original))
                if host == "codex":
                    rejected = self.pool(host, "register", *arguments, code=2)
                    self.assertIn("Codex default requires", rejected["error"])
                else:
                    self.pool(host, "register", *arguments)
                    self.assertIn("verified Codex package", self.claim(host, self.locate(host, request), code=2)["error"])
                    self.assertEqual(0, self.pool(host, "view", *CAPACITY)["admission"]["unbound_claims"])

        original = self.register("codex", "legacy-default", "Legacy default", pending_registration=True)
        graph_value = json.loads(original.read_bytes())
        graph_value["tasks"][0].pop("controlled_document_projection", None)
        graph_value["tasks"][0].update(role="default", task_type="evidence", state="RUNNING", owned_paths=[])
        original.write_text(json.dumps(graph_value), encoding="utf-8")
        rejected = self.pool("codex", "register", "--record", original, "--expect-sha256", digest(original), code=2)
        self.assertIn("requires its verified Codex claim", rejected["error"])

    def test_native_binding_exit_requires_current_child_and_first_credential(self):
        from tests.harness.dispatch.test_host_events import codex_startup_fixture

        for host in ("codex", "claude"):
            with self.subTest(host=host):
                request = host + "-delivery"
                original = self.register(host, request, request, light=host == "claude")
                claim = self.claim(host, self.locate(host, request))
                pm = self.pm_ids[host]
                owner = pm.partition(":")[2]
                scope = ("--root", self.project, "--pm-id", pm)
                creation = ("host-event", "creation", *scope, "--record", original, "--request-id", request,
                            "--task-id", claim["target"]["task_id"], "--claim-sha256", claim["previous_sha256"])
                home = self.workspace / "native-fixture"
                command = plugin_helper(self.plugins[host], self.project, POOL, native_home=home,
                                        codex_roles=self.codex_roles if host == "codex" else None)

                def run(*args, code=0, credential=None, thread=owner):
                    env = dict(self.env)
                    if host == "codex":
                        env["CODEX_THREAD_ID"] = thread
                    result = subprocess.run([*command, *map(str, args)], cwd=self.workspace, env=env,
                                            input=credential + "\n" if credential else None, text=True,
                                            capture_output=True, timeout=45)
                    self.assertEqual(code, result.returncode, result.stderr)
                    self.assertFalse(result.stdout if code else result.stderr)
                    payload = json.loads(result.stderr if code else result.stdout)
                    if code:
                        self.assertNotIn("delivery_credential", payload)
                    return payload

                # 只取一次创建参数。先读尚未完成的同一原生调用，再追加原完成事件。
                launch = run(*creation)
                marker = launch["dispatch_marker"]
                store = home / (".codex/sessions" if host == "codex" else ".claude/projects")
                parent, rows = self.creation_log(host, store, owner, marker, "xy-backend", False,
                                                 launch.get("native_arguments"))
                child_id = "agent-" + marker
                thread = None
                if host == "codex":
                    child_id = "/root/" + launch["native_arguments"]["task_name"]
                    pending_log, activity = codex_startup_fixture(parent.parent, owner=owner, workspace=self.project,
                        agent=child_id, acknowledgment=launch["startup_acknowledgment"], role="xy-backend")
                    thread = activity["payload"]["item"]["agent_thread_id"]
                    rows.insert(2, activity)
                    *prefix, completion = pending_log.read_bytes().splitlines(keepends=True)
                    pending_log.write_bytes(b"".join(prefix))
                else:
                    parent.parent.mkdir(parents=True)
                    pending_log = parent
                    completion = (json.dumps(rows.pop()) + "\n").encode()
                parent.write_text("".join(json.dumps(row) + "\n" for row in rows))
                submit = (*creation, "--native-parent-log", parent, "--native-call-id", "call_fixture")
                waiting = run(*submit, code=3)
                self.assertEqual(("waiting", True, "verify_original_native_call"),
                                 (waiting["status"], waiting["retryable"], waiting["next_action"]))
                self.assertNotIn("native_arguments", waiting)
                with pending_log.open("ab") as stream:
                    stream.write(completion)
                refused = run(*submit, "--agent-id", "another-child", code=2)
                self.assertEqual(("blocked", False), (refused["status"], refused["retryable"]))
                self.assertEqual(claim["claimed_sha256"], digest(original))
                bound = run(*submit, "--agent-id", child_id)
                ref = {"host": host, "agent_id": child_id}
                self.assertEqual(("bound", ref, "read_bound_task"),
                                 (bound["status"], bound["agent_ref"], bound["next_action"]))
                self.assertEqual(ref, task_in(original)["agent_ref"])
                replay = run(*submit, "--known-fingerprint", bound["fingerprint"], code=2)
                self.assertEqual(("bound", False, "already_issued", "recheck_original_bound_delivery"),
                                 (replay["status"], replay["retryable"], replay["delivery_status"], replay["next_action"]))
                self.assertEqual("unchanged", run(*creation, "--known-fingerprint", bound["fingerprint"])["status"])

                if host == "codex":
                    # 即使子线程正确，原跨宿主入口也不能拿公开参数替代受管命令。
                    self.assertNotIn("delivery_credential", bound.keys())
                    run("task-read", *scope, "--agent-id", child_id, thread=thread, code=2)
                    self.assertEqual("verified", self.writer_call(bound, None, "task-read")["status"])
                    continue
                # Claude 凭据只经 stdin。错误实例、错误凭据均不得消费首签，正确取包后不可再次使用。
                credential = bound["delivery_credential"]
                read = ("task-read", *scope, "--agent-id")
                denied = run(*read, child_id + "_wrong", code=2, credential=credential, thread=thread)
                self.assertEqual(denied, run(*read, child_id, code=2, credential="x" * 43, thread=thread))
                self.assertEqual(("credential_unverified", "credential", "unchanged"),
                                 (denied["reason"], denied["stage"], denied["retained_state"]))
                for private in (credential, "x" * 43, child_id, pm, str(self.project)):
                    self.assertNotIn(private, json.dumps(denied))
                accepted = run(*read, child_id, credential=credential, thread=thread)
                self.assertEqual(("verified", ref, request), (accepted["status"], accepted["task_pack"]["task"]["agent_ref"],
                                                               accepted["request_id"]))
                self.assertEqual(denied, run(*read, child_id, code=2, credential="x" * 43, thread=thread))
                duplicate = run(*read, child_id, code=2, credential=credential, thread=thread)
                self.assertEqual(("already_read", "read"), (duplicate["reason"], duplicate["retained_state"]))

    def test_current_codex_and_claude_creations_require_original_pool_and_native_proof(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.pm_ids[host] = host + ":" + str(uuid4())
                original = self.register(host, host + "-proof", "Current creation " + host, light=host == "claude")
                row = self.locate(host, "Current creation " + host)
                before = original.read_bytes()
                pending = self.update(host, row, {"claim": {"previous_sha256": row["sha256"]}}, code=2)
                self.assertIn("native creation claim requires", pending["error"])
                self.assertIn("native creation claim requires", self.update(
                    host, row, {"set": {"state": "RUNNING"}}, code=2)["error"])
                manifest = self.workspace / (host + "-manifest.json")
                value = {"schema_version": 1, "project_root": str(self.project), "records": [{"path": str(original),
                         "sha256": digest(original), "execution_roots": {row["task_id"]: str(self.project)}}],
                         "capacity": {"configured_writers": 2, "configured_subagents": 2, "host_available_subagents": 2}}
                manifest.write_text(json.dumps(value), encoding="utf-8")
                self.assertTrue(self.invoke(host, ADMISSION, "view", "--input", manifest)["candidates"])
                rejected = self.invoke(host, ADMISSION, "claim", "--input", manifest, "--record", original,
                                       "--request-id", row["request_id"], "--task-id", row["task_id"], code=2)
                self.assertIn("native creation claim requires", rejected["error"])
                self.assertEqual(before, original.read_bytes())

                claim = self.claim(host, row)
                fields = {"schema_version", "status", "target", "prior_state", "previous_sha256", "claimed_sha256"}
                if host == "codex":
                    fields.add("dispatch_marker")
                    self.assertEqual("codex-startup-ack-v1", claim["dispatch_marker"])
                self.assertEqual(fields, set(claim))
                self.assertEqual(host, task_in(original)["native_creation_host"])
                receipt = self.workspace / (host + "-claim.json")
                receipt.write_text(json.dumps(claim), encoding="utf-8")
                value["records"][0]["sha256"] = digest(original)
                manifest.write_text(json.dumps(value), encoding="utf-8")
                running = self.locate(host, row["goal"])
                before = original.read_bytes()
                reference = {"host": host, "agent_id": "unverified-child"}
                self.assertIn("first binding requires", self.update(
                    host, running, {"set": {"agent_ref": reference}}, code=2)["error"])
                self.assertIn("verified native creation", self.pool(host, "bind", "--receipt", receipt,
                              "--host", host, "--agent-id", "unverified-child", code=2)["error"])
                release = {"previous_sha256": claim["previous_sha256"], "prior_state": claim["prior_state"],
                           "outcome": "definitely_not_created"}
                self.assertIn("confirmed native release", self.update(host, running, {"release_claim": release}, code=2)["error"])
                self.assertIn("confirmed native release", self.invoke(host, ADMISSION, "release", "--input", manifest,
                              "--receipt", receipt, "--outcome", "definitely_not_created", code=2)["error"])
                self.assertIn("verified native noncreation", self.pool(host, "release", "--receipt", receipt,
                              "--outcome", "definitely_not_created", *CAPACITY, code=2)["error"])
                self.assertEqual("retained", self.pool(host, "release", "--receipt", receipt,
                                 "--outcome", "unknown", *CAPACITY)["status"])
                self.assertEqual(before, original.read_bytes())

                released = self.creation(host, claim, "xy-backend", refusal=True)
                available = self.locate(host, row["goal"])
                self.assertEqual(("released", claim["prior_state"], False),
                                 (released["status"], available["state"], available["active"]), released)
                retry = self.claim(host, available)
                self.assertNotEqual(claim["previous_sha256"], retry["previous_sha256"])
                bound = self.creation(host, retry, "xy-backend")
                selector = ("--task-id", row["task_id"]) if host == "codex" else ()
                pack = self.invoke(host, GRAPH, "task", "--input", original, *selector)
                self.assertEqual(("bound", bound["agent_ref"], digest(original)),
                                 (bound["status"], pack["task"]["agent_ref"], bound["record_sha256"]))
                self.assertNotIn("native_creation_host", pack["task"])
                if host == "codex":
                    self.assertNotIn("delivery_credential", bound.keys())
                    self.assertEqual(pack, self.writer_call(bound, None, "task-read")["task_pack"])
                else:
                    self.assertIn("delivery_credential", bound.keys())

    def test_writer_to_qa_is_available_from_each_physical_host_package(self):
        for host in self.plugins:
            with self.subTest(host=host):
                path = self.register(host, "writer-ready-" + host, "Writer readiness package smoke")
                result = self.pool(host, "writer-to-qa", "--record", path,
                                   "--request-id", "writer-ready-" + host, "--task-id", "api",
                                   "--expect-sha256", digest(path))
                self.assertEqual(("DECLARED", "waiting"), (result["writer"]["state"], result["writer"]["status"]))
                self.assertNotIn("qa", result)
                self.assertEqual(digest(path), result["record_sha256"])

    def test_packaged_pool_refuses_retired_standards_and_leaves_the_original_intact(self):
        archive = f"{BUILTIN_ENGINEERING.rsplit('/', 1)[0]}/history/{HISTORICAL_ENGINEERING_SHA}.md"
        # 先完成全部登记。任一宿主占用损坏后，跨 PM 的新登记应继续被阻止。
        paths = {host: self.register(host, "stale-rules-" + host, "Frozen standards") for host in self.plugins}
        for host, installed in self.plugins.items():
            with self.subTest(host=host):
                self.assertFalse((installed / archive).exists())
                path = paths[host]
                original = json.loads(path.read_bytes())
                freeze_engineering_source(original, HISTORICAL_ENGINEERING_SHA)
                path.write_text(json.dumps(original), encoding="utf-8")
                before = path.read_bytes()
                view = self.pool(host, "view", *CAPACITY)
                self.assertEqual([], view["tasks"])
                self.assertIn("builtin standards fingerprint is stale", view["errors"][0]["error"])
                self.assertEqual("blocked", self.pool(host, "recover")["status"])
                self.assertEqual(before, path.read_bytes())

    def test_packaged_pm_and_host_isolation_after_scratch_removal(self):
        project = self.project
        requests, stores = {}, {}
        legacy = Path(self.env["AWF_TASK_POOL_STATE_HOME"])
        for host in self.plugins:
            request = "isolation"
            scratch = Path(self.invoke(host, GRAPH, "scratch", "--root", project, "--request-id", request)["scratch_dir"])
            source = graph()
            source.update(request_id=request, active_paths=[], active_semantic_locks=[])
            for item in source["tasks"]:
                item["request_id"] = request
            record = scratch / "record.json"
            record.write_text(json.dumps(source), encoding="utf-8")
            registered = self.pool(host, "register", "--record", record, "--expect-sha256", digest(record))
            stores[host] = Path(registered["storage_path"])
            state = legacy if host == "antigravity" else self.data_root(host) / "task-pools"
            self.assertTrue(stores[host].is_relative_to(state))
            self.assertEqual(1, len(list(state.glob("projects/*/*/index.json"))))
            requests[host] = record
        # 同一个逻辑请求在两端不能共用临时原件。保留原请求槽和权限规划使用的项目摘要。
        self.assertEqual(len(self.plugins), len(set(requests.values())))
        for host, other in (("codex", "claude"), ("claude", "codex")):
            self.assertEqual(requests[host].parent.name, requests[other].parent.name)
            self.assertTrue(requests[host].parent.parent.name.endswith(
                "-" + hashlib.sha256(str(project).encode()).hexdigest()[:12]))
            refused = self.invoke(host, POOL, "view", "--root", project, "--pm-id", self.pm_ids[other], code=2)
            self.assertIn("PM identity of the current native host", refused["error"])
            self.assertNotIn(str(requests[other]), json.dumps(refused))
            # 缺少本端数据根时，另一端和旧池都存在也必须中止，不得把空池当成成功恢复。
            env = dict(self.env)
            key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
            del env[key]
            command = plugin_helper(self.plugins[host], project, POOL,
                                    codex_roles=self.codex_roles if host == "codex" else None)
            denied = subprocess.run([*command, "view", "--root", project, "--pm-id", self.pm_ids[host]], cwd=project, env=env,
                                    capture_output=True, text=True, timeout=45)
            self.assertEqual((2, ""), (denied.returncode, denied.stdout))
            self.assertIn(key, denied.stderr)
            # 同宿主另一个 PM 仍须遵守已有记录的写入保护。
            duplicate = self.invoke(host, POOL, "register", "--root", project, "--pm-id", host + ":other",
                                    "--record", requests[host], "--expect-sha256", digest(stores[host]), code=2)
            self.assertIn("request ownership overlaps another PM pool", duplicate["error"])
        for record in requests.values():
            shutil.rmtree(record.parent)
        for host, record in requests.items():
            recovered = self.pool(host, "view")
            self.assertEqual([], recovered["errors"])
            self.assertEqual({str(record)}, {row["record"] for row in recovered["tasks"]})
        # 复用同一原生 PM 字符串，换一个实际项目目录后仍得到空池。
        self.project = self.workspace / "different-clone"
        shutil.copytree(project, self.project, ignore=shutil.ignore_patterns(".awf"))
        for host in self.plugins:
            self.assertEqual(0, self.pool(host, "view")["registered_records"])
        request = "isolation"
        scratch = Path(self.invoke("antigravity", GRAPH, "scratch", "--root", self.project,
                                   "--request-id", request)["scratch_dir"])
        source = graph()
        source.update(request_id=request, active_paths=[], active_semantic_locks=[])
        for item in source["tasks"]:
            item["request_id"] = request
        counterpart = scratch / requests["antigravity"].name
        counterpart.write_text(json.dumps(source), encoding="utf-8")
        mode = project.stat().st_mode & 0o777
        project.chmod(0)
        try:
            registration = self.pool("antigravity", "register", "--record", counterpart,
                                     "--expect-sha256", digest(counterpart))
            self.assertNotEqual(stores["antigravity"].parent.parent, Path(registration["storage_path"]).parent.parent)
            self.assertEqual(1, self.pool("antigravity", "view")["registered_records"])
        finally:
            project.chmod(mode)
        self.project = project
        for host in self.plugins:
            self.assertEqual(1, self.pool(host, "view")["registered_records"])

    @unittest.skipUnless(sys.platform == 'darwin', 'plutil is a macOS registration check')
    def test_packaged_host_manifest_fields_match_macos_registration_queries(self):
        # 现有夹具已解出三份真实插件；只补两个最小市场索引以覆盖两端不同的 source 字段。
        codex_market = self.project / ".agents/plugins/marketplace.json"
        claude_market = self.project / ".claude-plugin/marketplace.json"
        for path, source in ((codex_market, {"source": "local", "path": "./plugins/xy-workflow"}),
                             (claude_market, "./plugins/xy-workflow")):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"name": "test-market", "plugins": [{"source": source}]}))
        plugin_manifests = [self.plugins[host] / f".{host}-plugin/plugin.json" for host in self.plugins]

        def extract(path, key):
            return ["/usr/bin/plutil", "-extract", key, "raw", "-o", "-", "--", str(path)]

        queries = [(extract(codex_market, "plugins.0.source.path"), "./plugins/xy-workflow"),
                   (extract(claude_market, "plugins.0.source"), "./plugins/xy-workflow"),
                   *((extract(path, "name"), "xy-workflow") for path in plugin_manifests)]
        for command, expected in queries:
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(expected, result.stdout.rstrip("\n"))

    def test_claude_packaged_observer_leaves_unregistered_project_and_stdout_untouched(self):
        plugin = self.plugins["claude"]
        declaration = json.loads((plugin / "hooks/hooks.json").read_bytes())["hooks"]
        self.assertIn("PostToolUse", declaration)
        self.assertIn("SubagentStop", declaration)
        self.assertIn("Stop", declaration)
        observer_groups = [group for group in declaration["PostToolUse"] if group.get("matcher") == "^(Agent|Task)$"]
        self.assertEqual(1, len(observer_groups))
        def snapshot():
            return {str(path) for path in self.workspace.rglob("*")}
        before = snapshot()
        raw = {"cwd": str(self.project), "session_id": "unregistered-observer",
               "hook_event_name": "SubagentStop", "last_assistant_message": "private body", "agent_id": "child",
               "transcript_path": str(self.workspace / "unregistered-observer.jsonl"),
               "agent_transcript_path": str(self.workspace / "unregistered-observer/subagents/agent-child.jsonl"),
               "background_tasks": [], "session_crons": []}
        result = subprocess.run(["bash", str(plugin / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                                 str(plugin / "lib/task_pool_cli.py"), "observe-claude"], cwd=self.project,
                                env={**self.env, "AGENT_WORKFLOW_PYTHON": sys.executable}, input=json.dumps(raw),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
        self.assertEqual(before, snapshot())

    def test_claude_packaged_observer_waits_for_short_pool_contention(self):
        import os
        import signal
        import time

        host = "claude"
        session = self.pm_ids[host].partition(":")[2]
        request = "claude-observer-lock"
        original = self.register(host, request, request, light=True, runnable=True)
        row = self.locate(host, request)
        created = self.creation(host, self.claim(host, row), "xy-backend")
        self.assertEqual("bound", created["status"], created)
        agent = created["agent_ref"]["agent_id"]
        credential = created["delivery_credential"]
        accepted = self.writer_call(created, credential, "task-read")
        verification, message = self.verify_writer(created, credential, accepted)
        scope = ("--request-id", request, "--task-id", row["task_id"], "--record", original)
        self.pool(host, "arm-claude-observation", *scope, "--expect-sha256", digest(original))
        observer, = self.state.rglob("claude-closeout-observation.json")
        inbox = observer.with_name("claude-closeout-inbox.json")
        before = observer.read_bytes()
        plugin = self.plugins[host]
        command = ["bash", str(plugin / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                   str(plugin / POOL), "observe-claude"]
        base = {"cwd": str(self.project), "session_id": session}
        launch = {**base, "hook_event_name": "PostToolUse", "tool_name": "Agent",
                  "tool_use_id": "fixture-agent", "tool_response": {"status": "async_launched", "agentId": agent}}
        completion = {**base, "hook_event_name": "SubagentStop", "agent_id": agent,
                      "transcript_path": str(self.workspace / f"{session}.jsonl"),
                      "agent_transcript_path": str(self.workspace / session / "subagents" / f"agent-{agent}.jsonl")}
        stop = {**base, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []}

        def start(event):
            process = subprocess.Popen(command, cwd=self.project, env=self.env, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.addCleanup(process.wait, timeout=8)
            process.stdin.write(json.dumps(event))
            process.stdin.close()
            process.stdin = None
            return process

        def wait_queued(name, **fields):
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                if inbox.exists():
                    events = json.loads(inbox.read_bytes())["events"]
                    if any(row["projection"]["hook_event_name"] == name and all(
                            row["projection"].get(key) == value for key, value in fields.items()) for row in events):
                        return
                time.sleep(0.01)
            self.fail(f"{name} was not durably queued while the PM lock was held")

        with directory_lock(observer.parent, "pm-task-pool"):
            blocked = start({**launch, "tool_response": {"status": "async_launched", "agentId": "different-agent"}})
            diagnostic = blocked.communicate(timeout=8)
            self.assertEqual(before, observer.read_bytes())
            wait_queued("PostToolUse")
            self.assertEqual((1, "", "xy-workflow: Claude closeout observation deferred because an observation lock stayed busy\n"),
                             (blocked.returncode, *diagnostic))
        self.assertEqual("deferred", self.pool(host, "claude-observation", *scope)["status"])

        # 两个 Hook 同时等待。让完成进程先取得 PM 锁，启动仍须按独立入口的接收顺序应用。
        with directory_lock(observer.parent, "pm-task-pool"):
            first = start(launch)
            wait_queued("PostToolUse")
            os.kill(first.pid, signal.SIGSTOP)
            try:
                early_stop = start(stop)
                wait_queued("Stop")
                second = start({**completion, "last_assistant_message": message})
                wait_queued("SubagentStop")
            except BaseException:
                os.kill(first.pid, signal.SIGCONT)
                raise
        try:
            self.assertEqual(("", ""), second.communicate(timeout=8))
            self.assertEqual(("", ""), early_stop.communicate(timeout=8))
        finally:
            os.kill(first.pid, signal.SIGCONT)
        self.assertEqual(("", ""), first.communicate(timeout=8))
        self.assertEqual((0, 0, 0), (first.returncode, second.returncode, early_stop.returncode))
        self.assertEqual("deferred", self.pool(host, "claude-observation", *scope)["status"])
        # 子任务回执已可独立登记。过早的父 Stop 仍不能证明收尾，后续无正文的停止要重新观察清单。
        self.publish_writer(created, verification, message)
        for event in ({**completion, "agent_id": "different-child", "agent_transcript_path": str(
                self.workspace / session / "subagents" / "agent-different-child.jsonl")}, stop):
            with directory_lock(observer.parent, "pm-task-pool"):
                waiting = start(event)
                with self.assertRaises(subprocess.TimeoutExpired):
                    waiting.communicate(timeout=0.6)
            self.assertEqual(("", ""), waiting.communicate(timeout=8))
            self.assertEqual(0, waiting.returncode)
        clear = self.pool(host, "claude-observation", *scope)
        self.assertEqual("observed", clear["status"])
        final, = json.loads(observer.read_bytes())["batches"].values()
        self.assertEqual(3, final["sequence"])
        retained, proof, terminal = (self.workspace / name for name in ("result.log", "preservation.json", "terminal.json"))
        retained.write_text("preserved fixture result")
        proof.write_text(json.dumps([{"path": str(retained), "sha256": digest(retained)}]))
        plan = self.pool(host, "closeout", "--request-id", request, "--preservation", proof)
        terminal.write_text(json.dumps({"schema_version": 1, "outcome": "completed",
                                        "agent_ref": {"host": host, "agent_id": agent},
                                        "preservation": plan["preservation"],
                                        "native_evidence": clear["native_evidence"],
                                        "claude_completion": clear["claude_completion"]}))
        for nonclear in ([{"id": "busy"}], None):
            with self.subTest(background_tasks=nonclear):
                with directory_lock(observer.parent, "pm-task-pool"):
                    later = start({**stop, "background_tasks": nonclear})
                    later.communicate(timeout=8)
                    self.assertEqual(1, later.returncode)
                rejected = self.pool(host, "finish-closeout", *scope, "--expect-sha256", digest(original),
                                     "--evidence", terminal)
                self.assertEqual("claude_native_observation_unavailable", rejected["cleanup"]["reason"])
                self.assertFalse(rejected["updated"])
                observed = self.pool(host, "claude-observation", *scope)
                inventory = json.loads(Path(observed["claude_completion"]["inventory_evidence"]["path"]).read_bytes())
                self.assertEqual("unknown" if nonclear is None else "occupied", inventory["background_tasks"])
        with directory_lock(observer.parent, "pm-task-pool"):
            earlier = start(stop)
            wait_queued("Stop", background_tasks="clear")
            later = start({**stop, "background_tasks": [{"id": "busy"}]})
            wait_queued("Stop", background_tasks="occupied")
        for process in (earlier, later):
            self.assertEqual(("", ""), process.communicate(timeout=8))
            self.assertEqual(0, process.returncode)
        newest = self.pool(host, "claude-observation", *scope)
        inventory = json.loads(Path(newest["claude_completion"]["inventory_evidence"]["path"]).read_bytes())
        self.assertEqual("occupied", inventory["background_tasks"])
        repeated = start(completion)
        self.assertEqual(("", ""), repeated.communicate(timeout=8))
        self.assertEqual(0, repeated.returncode)
        self.assertEqual("deferred", self.pool(host, "claude-observation", *scope)["status"])
        refreshed = start(stop)
        self.assertEqual(("", ""), refreshed.communicate(timeout=8))
        self.assertEqual(0, refreshed.returncode)
        self.assertEqual("observed", self.pool(host, "claude-observation", *scope)["status"])
        final, = json.loads(observer.read_bytes())["batches"].values()
        # 已核验的完成标记不可被后到的无正文事件覆盖。它只撤销清单，重新收到 Stop 才递增。
        self.assertEqual((7, digest(verification)), (final["sequence"], final["completion"]["writer_verification_sha256"]))

        def save_terminal():
            current = self.pool(host, "claude-observation", *scope)
            prior = json.loads(terminal.read_bytes())
            prior.update(native_evidence=current["native_evidence"], claude_completion=current["claude_completion"])
            terminal.write_text(json.dumps(prior))

        save_terminal()
        witnessed = json.loads(terminal.read_bytes())
        original_sha = digest(original)
        with directory_lock(observer.parent, "pm-task-pool"):
            later_completion = start(completion)
            wait_queued("SubagentStop")
            later_completion.communicate(timeout=8)
            self.assertEqual(1, later_completion.returncode)
        finish = (*scope, "--expect-sha256", original_sha, "--evidence", terminal)
        rejected = self.pool(host, "finish-closeout", *finish)
        self.assertEqual(("deferred", False), (rejected["status"], rejected["updated"]))
        self.assertEqual(original_sha, digest(original))
        self.assertTrue(observer.is_file())
        self.assertTrue(Path(witnessed["native_evidence"]["path"]).is_file())
        self.assertEqual("deferred", self.pool(host, "claude-observation", *scope)["status"])
        fresh_stop = start(stop)
        self.assertEqual(("", ""), fresh_stop.communicate(timeout=8))
        self.assertEqual(0, fresh_stop.returncode)
        final, = json.loads(observer.read_bytes())["batches"].values()
        self.assertEqual(8, final["sequence"])
        save_terminal()
        first_finish = self.pool(host, "finish-closeout", *finish)
        self.assertEqual(("completed", True), (first_finish["status"], first_finish["updated"]))
        replay = self.pool(host, "finish-closeout", *finish)
        self.assertEqual(("completed", False), (replay["status"], replay["updated"]))

    def test_codex_user_role_reuses_the_exact_candidate_template(self):
        from native_config.preparation import load

        plugin = self.plugins["codex"]
        source = load(plugin)
        candidate, = (entry for entry in source.candidates if entry.name == "xy-backend")
        # 只核对隔离用户目录的真实角色字节，原生发现与启动分别取证。
        local_role = self.workspace / "candidate-user/.codex/agents/xy-backend.toml"
        local_role.parent.mkdir(parents=True)
        local_role.write_bytes(candidate.body)
        template = "native-agent-templates/codex/xy-backend.toml"
        self.assertEqual(source.package_sha256, digest(plugin / "sources.json"))
        manifest = json.loads((plugin / "sources.json").read_bytes())
        self.assertEqual(manifest["plugin_version"], source.version)
        self.assertEqual(manifest["payload_sha256"][template], digest(plugin / template))
        self.assertEqual(candidate.body, local_role.read_bytes())
        self.assertEqual(tomllib.loads((plugin / template).read_text()), tomllib.loads(local_role.read_text()))
        self.assertNotIn(str(plugin.resolve()).encode(), candidate.body)
        self.assertIn(b"Codex managed role bootstrap v1: xy-backend", candidate.body)
        self.assertNotIn(b"__XY_WORKFLOW_PLUGIN_ROOT__", candidate.body)

    def test_codex_managed_role_bootstraps_original_source_and_only_current_bound_pack(self):
        installed = self.plugins["codex"]
        role = "xy-backend"
        template = installed / f"native-agent-templates/codex/{role}.toml"
        instructions = tomllib.loads(template.read_text())["developer_instructions"]
        self.project = self.project.rename(self.workspace / "project 'literal' $(echo unquoted)")
        record = self.register("codex", "managed-role", "managed role", light=True)
        row = self.locate("codex", "managed role")
        claim = self.claim("codex", row)
        pm = self.pm_ids["codex"]
        owner = pm.split(":", 1)[1]
        manifest = installed / "sources.json"
        source_sha = digest(manifest)
        retention = self.pool("codex", "view")["codex_source_retention"]
        self.assertEqual("blocked", retention["status"])
        self.assertEqual(source_sha, retention["active_claims"][0]["source"]["manifest_sha256"])
        bound = self.creation("codex", claim, role)
        self.assertEqual(("bound", "issued"), (bound["status"], bound["delivery_status"]))
        self.assertNotIn("delivery_credential", bound.keys())
        child = bound["agent_ref"]["agent_id"]
        thread = bound["native_creation_evidence"]["startup"]["thread_id"]
        command = bound["delivery_command"]
        self.assertTrue(command.startswith(instructions.split("```text\n")[1].split("\n```")[0] + " "))
        expected = self.invoke("codex", GRAPH, "task", "--input", record)
        grant, = self.state.rglob("task-delivery-*.json")
        marker = grant.with_suffix(".issued")
        key = json.loads(marker.read_bytes())["key"]
        self.assertFalse(key in json.dumps(bound))
        for file in (grant, marker):
            self.assertFalse(file.stat().st_mode & 0o077)
        original = grant.read_bytes()

        def run(cmd=command, *, current=thread, **overrides):
            env = {**self.env, **overrides}
            if current is not None:
                env["CODEX_THREAD_ID"] = current
            result = subprocess.run(["/bin/bash", "-c", cmd], cwd=self.workspace, env=env, text=True,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
            self.assertFalse(key in result.stdout + result.stderr)
            return result

        def denied(*args, **options):
            result = run(*args, **options)
            self.assertNotEqual(0, result.returncode)
            self.assertEqual("", result.stdout)
            self.assertTrue(original == grant.read_bytes())
            return result.stderr

        # 首签前任何拒绝都保留同一授权，包括命令找不到解释器或未带实际线程环境。
        self.assertIn("Python >= 3.11", denied(AGENT_WORKFLOW_PYTHON=str(self.workspace / "missing")))
        unknown = denied(current=None)
        self.assertEqual("instance_unverified", json.loads(unknown)["reason"])
        self.assertEqual(unknown, denied(current=owner))
        self.assertEqual(unknown, denied(command.replace(child, child + "_wrong")))
        self.assertEqual(unknown, denied(command.replace("--role xy-backend", "--role xy-qa")))
        self.assertEqual(unknown, denied(command.replace("--request-id managed-role", "--request-id wrong")))
        mismatch = denied(command[:-1] + ("1" if command[-1] != "1" else "0"))
        self.assertEqual("delivery_mismatch", json.loads(mismatch)["reason"])
        repeated = denied(command + " --task-id private-invalid-argument")
        malformed = denied(command + " --extra private-invalid-argument")
        self.assertEqual(malformed, repeated)
        self.assertEqual("delivery_command_required", json.loads(malformed)["reason"])
        for private in (child, pm, thread, str(self.project), command[-64:], "private-invalid-argument"):
            self.assertNotIn(private, unknown + mismatch + malformed)
        self.assertEqual(command, self.writer_call(bound, None, "task-refresh")["delivery_command"])

        # 锚点和代码被替换时不得执行任何未校验的字节，即使版本标签没有变化。
        seal, = self.state.rglob("codex-worker-*.json")
        changed = json.loads(seal.read_bytes())
        changed["claim"]["previous_sha256"] = "0" * 64
        reference = json.loads(original)["facts"]["complete"]
        durable = self.stored_record("codex", reference["path"])
        self.assertEqual(expected, json.loads(durable.read_bytes()))
        touched = self.workspace / "unverified"
        for path, replacement in (
                (seal, json.dumps(changed).encode()),
                (durable, b"{}"),
                (manifest, manifest.read_bytes() + b"\n"),
                (installed / "lib/python_runtime.sh", f'touch "{touched}"\n'.encode()),
                (installed / "plugins/source_pack.py", f'open("{touched}", "w").close()\n'.encode()),
                (installed / "plugins/codex_worker.py", f'open("{touched}", "w").close()\n'.encode()),
                (installed / "lib/harness/dispatch/task_delivery.py", f'open("{touched}", "w").close()\n'.encode())):
            before = path.read_bytes()
            try:
                path.write_bytes(replacement)
                denied()
                self.assertFalse(touched.exists())
            finally:
                path.write_bytes(before)

        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(run, [command, command]))
        ok, = [item for item in results if item.returncode == 0]
        self.assertFalse(next(item for item in results if item.returncode != 0).stdout)
        result = json.loads(ok.stdout)
        self.assertEqual(("verified", role, bound["agent_ref"], expected),
                         (result["status"], result["role"], result["agent_ref"], result["task_pack"]))
        self.assertEqual((str(installed), source_sha), (result["source_root"], result["source_sha256"]))
        self.assertEqual(digest(durable), result["pack_sha256"])
        # 即使收件方丢失 stdout，后续恢复仍依原池 read，不能由 PM 再签同一版本。
        status, = self.pool("codex", "resume-view", "--request-id", row["request_id"])["in_flight"]
        self.assertEqual("read", status["delivery_status"])
        replay = run()
        self.assertEqual((2, ""), (replay.returncode, replay.stdout))
        self.assertEqual(("already_read", "read"), (json.loads(replay.stderr)["reason"],
                                                   json.loads(replay.stderr)["retained_state"]))
        self.invoke("codex", POOL, "task-refresh", "--root", self.project, "--pm-id", pm,
                    "--request-id", row["request_id"], "--task-id", row["task_id"], "--agent-id", child,
                    code=2, thread=owner)

    def test_packaged_closeout_keeps_evidence_and_retries_same_request(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.check_packaged_closeout(host)

    def check_packaged_closeout(self, host):
        request = host + "-closing"
        original = self.register(host, request, request, light=True, runnable=True)
        pm = self.pm_ids[host]
        report = self.pool(host, "closeout", "--request-id", request)
        self.assertEqual("request_contains_unaccepted_work", report["reason"])
        claim = self.claim(host, self.locate(host, request))
        creation = self.creation(host, claim, "xy-backend")
        agent = creation["agent_ref"]
        # 两端已首签、尚未取包。即使持有当前 SHA，普通状态更新也不得绕过正式交付。
        before = record_path(original).read_bytes()
        row = self.locate(host, request)
        self.assertEqual(host, task_in(original)["native_creation_host"])
        rejected = self.update(host, row, {"set": {"state": "BUILD_VERIFIED"}}, code=2)
        self.assertIn("writer-to-qa", rejected["error"])
        self.assertEqual(before, record_path(original).read_bytes())
        credential = creation.get("delivery_credential")
        accepted = self.writer_call(creation, credential, "task-read")
        verification, message = self.verify_writer(creation, credential, accepted)
        if host == "claude":
            scope = ("--request-id", request, "--task-id", row["task_id"], "--record", original)
            self.pool(host, "arm-claude-observation", *scope, "--expect-sha256", digest(original))
            plugin = self.plugins[host]

            def observe(event):
                raw = {**event, "session_id": pm.partition(":")[2], "cwd": str(self.project)}
                hook = subprocess.run(["bash", str(plugin / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                                       str(plugin / POOL), "observe-claude"], cwd=self.project, env=self.env,
                                      input=json.dumps(raw), capture_output=True, text=True, timeout=30)
                self.assertEqual((0, "", ""), (hook.returncode, hook.stdout, hook.stderr))

            observe({"hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "fixture-agent",
                     "tool_response": {"status": "completed", "agentId": agent["agent_id"], "content": message}})
        self.publish_writer(creation, verification, message)

        scratch = Path(self.invoke(host, GRAPH, "scratch", "--root", self.project, "--request-id", request)["scratch_dir"])
        proof, log, unused = (scratch / name for name in ("preserved.json", "native.log", "regenerable.txt"))
        if host == "codex":
            startup = creation["native_creation_evidence"]["startup"]
            metadata = scratch / "child-metadata.json"
            metadata.write_bytes(Path(startup["source"]).read_bytes().splitlines()[0])
            log.write_text(json.dumps({"method": "thread/closed", "params": {"threadId": startup["thread_id"]}}))
        else:
            log.write_text("verified native close and delivery evidence")
        deliverable = self.workspace / (host + "-actual-result.bin")
        deliverable.write_bytes(bytes((255, 254)) * 100)
        unused.write_text("temporary output")
        proof.write_text(json.dumps([{"path": str(path), "sha256": digest(path)} for path in (log, deliverable)]))
        preview = self.pool(host, "closeout", "--request-id", request, "--preservation", proof)
        target, = preview["targets"]
        self.assertEqual(agent, target["agent_ref"])

        evidence = scratch / "terminal.json"
        observation = {"schema_version": 1, "agent_ref": agent, "outcome": "closed",
                       "native_evidence": {"path": str(log), "sha256": digest(log)},
                       "preservation": preview["preservation"]}
        if host == "codex":
            observation["codex_agent_evidence"] = {"path": str(metadata), "sha256": digest(metadata)}
        args = ("--request-id", request, "--task-id", target["task_id"], "--record", original,
                "--expect-sha256", target["sha256"], "--evidence", evidence)
        evidence.write_text(json.dumps({**observation, "agent_ref": {"host": host, "agent_id": "different"}}))
        self.assertIn("exact native ID", self.pool(host, "finish-closeout", *args, code=2)["error"])
        evidence.write_text(json.dumps(observation))

        if host == "codex":
            for native in ({"method": "thread/status/changed",
                            "params": {"threadId": startup["thread_id"], "status": {"type": "notLoaded"}}},
                           {"id": 1, "result": {"status": "unsubscribed"}},
                           {"method": "thread/closed", "params": {"threadId": "foreign-thread"}},
                           {"method": "turn/completed",
                            "params": {"threadId": startup["thread_id"], "turn": {"id": "turn", "status": "completed"}}}):
                other_event = scratch / "other-event.json"
                other_event.write_text(json.dumps(native))
                evidence.write_text(json.dumps({**observation,
                                                "native_evidence": {"path": str(other_event), "sha256": digest(other_event)}}))
                rejected = self.pool(host, "finish-closeout", *args)
                self.assertEqual({"status": "deferred", "reason": "native_terminal_unconfirmed"}, rejected["cleanup"])
                self.assertFalse(rejected["updated"])
                self.assertTrue(unused.is_file())
            evidence.write_text(json.dumps(observation))

        if host == "claude":
            self.pool(host, "arm-claude-observation", *scope, "--expect-sha256", target["sha256"])
            observe({"hook_event_name": "Stop", "background_tasks": [], "session_crons": []})
            current = self.pool(host, "claude-observation", *scope)
            evidence.write_text(json.dumps({**observation, "outcome": "completed",
                                            "native_evidence": current["native_evidence"],
                                            "claude_completion": current["claude_completion"]}))
            out = self.pool(host, "finish-closeout", *args)
            self.assertEqual(("completed", True), (out["status"], out["updated"]))
            self.assertEqual({"status": "applied", "removed_observation_batches": 1, "removed_files": 2}, out["cleanup"])
            self.assertTrue(unused.is_file() and log.is_file() and proof.is_file() and evidence.is_file())
            retried = self.pool(host, "finish-closeout", *args)
            self.assertEqual((False, out["sha256"]), (retried["updated"], retried["sha256"]))
            self.assertEqual({"status": "skipped", "reason": "no_owned_temporary_state", "removed_files": 0},
                             retried["cleanup"])
            return

        overlap = self.project / (host + "-second-original.json")
        other = json.loads(original.read_bytes())
        other["task"].pop("agent_ref")
        overlap.write_text(json.dumps(other))
        self.invoke(host, POOL, "register", "--root", self.project, "--pm-id", host + ":other",
                    "--record", overlap, "--expect-sha256", digest(overlap))
        # 同名请求仍在使用时不得清缓存。以首绑锚确认游标对应的原始父日志。
        anchor, = self.state.glob("**/codex-parent/binding-*.json")
        cursor, = anchor.parent.glob("cursor-*.json")
        parent = Path(json.loads(anchor.read_bytes())["binding"]["parent"])
        cursor_bytes = cursor.read_bytes()
        self.assertEqual(str(parent), json.loads(cursor_bytes)["scope"]["path"])
        retained = {path: path.read_bytes() for path in
                    (anchor, parent, Path(startup["source"]), metadata, log, proof, evidence, verification)}
        out = self.pool(host, "finish-closeout", *args)
        self.assertEqual(("closed", True, "skipped", 0), (out["status"], out["agent_retired"],
                                                          out["cleanup"]["status"], out["cleanup"]["removed_files"]))
        self.assertEqual("shared_request_scratch", out["cleanup"]["reason"])
        self.assertEqual(cursor_bytes, cursor.read_bytes())
        self.assertTrue(unused.is_file())
        retained[record_path(original)] = record_path(original).read_bytes()

        self.invoke(host, POOL, "archive", "--root", self.project, "--pm-id", host + ":other",
                    "--record", overlap, "--expect-sha256", digest(overlap))
        command = ("cleanup-scratch", "--root", self.project, "--pm-id", pm, "--request-id", request)
        scan = self.invoke(host, GRAPH, *command, "--dry-run")
        # 原取包仅存于持久槽。预览须保留实际还在 scratch 的交付原件、执行回执和日志。
        check, = json.loads(record_path(verification).read_bytes())["checks"]
        for artifact in (verification, Path(check["run_evidence"]["path"]), Path(check["output"]["path"])):
            self.assertIn(artifact.relative_to(scratch).as_posix(), scan["kept_files"])
            retained.setdefault(artifact, artifact.read_bytes())
        self.assertNotIn(unused.name, scan["kept_files"])
        unused.write_text("changed since scan")
        self.invoke(host, GRAPH, *command, "--expect-sha256", scan["snapshot_sha256"], code=2)

        # 解除占用后首次重试仅回收游标，后续重放不再删除文件或更新原件。
        self.assertEqual(cursor_bytes, cursor.read_bytes())
        for expected in ({"status": "applied", "removed_files": 1, "removed_observation_batches": 0},
                         {"status": "skipped", "reason": "no_owned_temporary_state", "removed_files": 0}):
            result = self.pool(host, "finish-closeout", *args)
            self.assertEqual((False, out["sha256"]), (result["updated"], result["sha256"]))
            self.assertEqual(expected, result["cleanup"])
            self.assertFalse(os.path.lexists(cursor))
            for path, before_bytes in retained.items():
                self.assertEqual(before_bytes, path.read_bytes(), path)
        self.assertTrue(original.is_file() and log.is_file() and proof.is_file() and evidence.is_file())
        self.assertEqual(bytes((255, 254)) * 100, deliverable.read_bytes())
        self.assertEqual("changed since scan", unused.read_text())

    def test_packaged_projection_checks_evidence_bytes_on_every_host(self):
        from tests.harness.qa.test_foundation_qa import FoundationQATest

        for host in self.plugins:
            with self.subTest(host=host), ExitStack() as cleanup:
                candidate = FoundationQATest()
                cleanup.callback(candidate.doCleanups)
                candidate.setUp()
                self.check_host_projection(host, candidate)

    def check_host_projection(self, host, candidate):
        from base64 import b64decode

        self.project = candidate.root
        (self.project / "project.yaml").write_bytes((PACK / "project.yaml").read_bytes())
        name = "docs/plans/current.md"
        plan = self.project / name
        plan.parent.mkdir()
        reviewed = self.workspace / "reviewed.md"
        reviewed.write_bytes((PACK / "templates/docs/PLAN.md").read_bytes())
        plan.write_bytes(reviewed.read_bytes())
        appendix_name = "docs/plans/attachments.md"
        appendix = self.project / appendix_name
        reviewed_appendix = self.workspace / "reviewed-attachments.md"
        # 同批主题中已有的链接在它被用作本轮直接证据时也应验证。再下一层仍是普通定位。
        reviewed_appendix.write_text(reviewed.read_text().replace("stable-topic-id", "attachments")
                                     + "\n[附件](../attachment.bin) [背景](../background.md)\n")
        appendix.write_bytes(reviewed_appendix.read_bytes())
        (self.project / "docs/background.md").write_text("[历史背景](retired.md)\n")
        # 附件和引用说明是已存在的项目资料。登记后只允许投影受审主题，负例破坏的
        # 引用和附件必须按原字节还原，不能靠再次登记把新文件追认为基线。
        attachment = self.project / "docs/attachment.bin"
        artifact = self.project / "docs/capture.png"
        artifact.write_bytes(b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                                       "/x8AAwMCAO+jOqQAAAAASUVORK5CYII="))
        proof = self.project / "docs/current.md"
        attachment.write_bytes(b"attachment")
        valid_proof = (f"![图片](capture.png) SHA256={digest(artifact)}\n"
                       f"![引用图片][证物] SHA256={digest(artifact)}\n\n[证物]: capture.png\n"
                       "`![示例](not-an-image.png)`\n")
        proof.write_text(valid_proof)
        source = candidate.ordinary_source()
        source["requirements_fingerprint"] = "a" * 64
        # 此处只模拟 Foundation 夹具的三项 Web 探针输入，检查实际受审样本字节。
        # 宿主包真实执行验证并校验交接，夹具不代表真实浏览器的验收。
        probe = {"platform": "web", "tool": "project-e2e", "interaction": "foundation-v1",
                 "visual": "feature-v1", "accessibility": "approved ui"}
        command = ("grep -Fx foundation-v1 src/foundation.py && grep -Fx feature-v1 src/feature.py"
                   " && grep -Fx 'approved ui' docs/ui.md")
        source["tasks"][2]["verification_commands"] = [{"run": command, "expected": "exit 0", "probe": probe}]
        frozen = candidate.freeze(source)
        frozen = candidate.update(frozen, "qa", {"freeze_qa_scope": {
            "scope_ref": frozen["tasks"][2]["qa_scope_ref"], "projection_paths": [name, appendix_name]}})
        record = self.project / f"{host}-projection.json"
        scratch = Path(self.invoke(host, GRAPH, "scratch", "--root", self.project,
                                   "--request-id", frozen["request_id"])["scratch_dir"])
        _, qa = self.accept_host_candidate(host, frozen, record, scratch, self.project)
        refs = qa["request_receipt"]

        def approved(before, evidence=""):
            body = before.replace("已验收版本: `none`", "已验收版本: `v1`")
            heading = "## 验收结果与当前已交付行为\n\n"
            body = body.replace(heading + body.split(heading)[1].split("\n")[0], heading + "已独立验证。")
            return (body + "\n## 批准依据与必要证据\n\n- 批准依据: requirements_approved@" + "a" * 64 +
                    "\n- 验收证据: " + refs["handoff"]["sha256"] + evidence + "\n")

        projected = approved(reviewed.read_text(), " [本轮证据](../current.md) [附件清单](attachments.md)")
        projected_appendix = approved(reviewed_appendix.read_text())
        proposed = self.workspace / "proposed.md"
        proposed.write_text(approved(reviewed.read_text()))
        entry = {"path": name, "reviewed": {"path": str(reviewed), "sha256": digest(reviewed)},
                 "projected_sha256": hashlib.sha256(projected.encode()).hexdigest()}
        appendix_entry = {"path": appendix_name, "reviewed": {
            "path": str(reviewed_appendix), "sha256": digest(reviewed_appendix)},
            "projected_sha256": hashlib.sha256(projected_appendix.encode()).hexdigest()}
        operation = {"record_qa_projection": {"adapter": "project.yaml", "documents": [entry, appendix_entry]}}
        original = record.read_bytes()
        pending = self.pool(host, "archive", "--record", record, "--expect-sha256", digest(record), code=2)
        self.assertEqual("required_plan_projection_pending", pending["error"])
        preview = self.pool(host, "preflight-qa-projection", "--record", record,
                            "--expect-sha256", digest(record), "--request-id", frozen["request_id"],
                            "--task-id", "qa", "--document", name, "--reviewed", reviewed,
                            "--expect-document-sha256", digest(reviewed), "--after-image", proposed,
                            "--after-image-sha256", digest(proposed))
        self.assertEqual("validated", preview["status"])
        result = preview["patch"]["tasks"]["qa"]["record_qa_projection"]
        self.assertEqual([dict(entry, projected_sha256=digest(proposed))], result["documents"])
        self.assertEqual((original, reviewed.read_bytes()), (record.read_bytes(), plan.read_bytes()))
        plan.write_text(projected)
        appendix.write_text(projected_appendix)
        row = {"task_id": "qa", "record": record, "sha256": digest(record)}
        for declaration, error in (
            ("[结果](capture.png) SHA256=" + "0" * 64, "SHA256 与链接文件的实际字节不符"),
            ("![图片](capture.png) SHA256=" + "0" * 64, "SHA256 与链接文件的实际字节不符"),
            ("![图片][证物] SHA256=" + "0" * 64 + "\n\n[证物]: capture.png", "SHA256 与链接文件的实际字节不符"),
            ("![图片][证物]\n\n[证物]: missing.png", "目标不存在"),
        ):
            proof.write_text(declaration + "\n")
            self.assertIn(error, self.update(host, row, operation, code=2)["error"])
            self.assertEqual(original, record.read_bytes())
        proof.write_text(valid_proof)
        attachment.unlink()
        broken = self.update(host, row, operation, code=2)
        self.assertRegex(broken["error"], r"attachments\.md:\d+: 目标不存在：'\.\./attachment\.bin'")
        self.assertEqual(original, record.read_bytes())
        attachment.write_bytes(b"attachment")
        self.update(host, row, operation)
        qa = next(task for task in json.loads(record.read_bytes())["tasks"] if task["id"] == "qa")
        self.assertEqual(entry, qa["qa_projection"]["documents"][0])
        archived = self.pool(host, "archive", "--record", record, "--expect-sha256", digest(record))
        self.assertEqual("archived", archived["status"])

    def test_codex_prototype_only_single_packs_are_claimed_and_bound_before_handoff(self):
        from tests.harness.integration.test_plugin_workflow_contract import visual_request
        self.env["CODEX_THREAD_ID"] = self.pm_ids["codex"].split(":", 1)[1]
        # 正常仅原型入口直接消费两个独立单包，测试不建 Full 图或生产 QA。
        # 两个包可共享同一请求、角色与别名，用真实目标和领取回执区分执行身份。
        example, _ = visual_request("UI-Page")
        receipts, paths = [], []
        # 在已有原型工作区追加独立页面。未建立的共同父目录仍由原资源锁保守
        # 占用；此夹具提供真实节点，不把未来目录的名称语义冒充已知事实。
        pages = self.project / "docs/standards/prototype"
        pages.mkdir(parents=True)
        for name in ("checkout", "settings"):
            (pages / (name + ".html")).write_text("<main></main>", encoding="utf-8")
        for name in ("checkout", "settings"):
            task = json.loads(json.dumps(example["tasks"][0]))
            task.update(workflow_level="Light", id=name, state="DECLARED", blocks=[],
                        goal=name, input_contracts=["user:确认的页面需求"], output_contracts=["可审阅原型"],
                        verification_commands=["检查原型页面"], acceptance_evidence=["静态核验"],
                        owned_paths=["docs/standards/prototype/" + name + ".html"])
            for doc in task["controlled_document_access"]["documents"]:
                doc["applies_to"] = task["owned_paths"]
            pack = {key: example[key] for key in ("schema_version", "standards_contract", "ui_contract")}
            pack.update(task=task, request_scope="prototype_only", approved_gates=[])
            path = self.project / (name + ".json")
            path.write_text(json.dumps(pack), encoding="utf-8")
            def prepare(code=0):
                params = ("--register", "--title", name, "--record", path, "--task-id", name,
                          "--request-id", task["request_id"], "--expect-sha256", digest(path), *CAPACITY)
                return self.pool("codex", "claim", *params, code=code)
            before = project_files(self.workspace)
            self.assertIn("approvals", prepare(code=2)["error"])
            self.assertEqual(before, project_files(self.workspace))
            for scope in ("discussion_only", "implementation", None):
                value = {**pack, "request_scope": scope}
                if scope is None:
                    value.pop("request_scope")
                self.invoke("codex", GRAPH, "validate", value=value, code=2)
            pack["approved_gates"] = ["requirements_approved"]
            path.write_text(json.dumps(pack), encoding="utf-8")
            if name == "checkout":
                # Light 只声明实质方案正文时，由原包计算批准门。即使需求已批，
                # 缺少该决定的当前批准，也不能因未手写派生门名而创建池记录。
                decision = {"id": "retry", "content": "提交失败后保留输入并允许重试"}
                task["solution_decisions"] = [decision]
                path.write_text(json.dumps(pack), encoding="utf-8")
                before = project_files(self.workspace)
                self.assertIn("approvals", prepare(code=2)["error"])
                self.assertEqual(before, project_files(self.workspace))
                self.invoke("codex", GRAPH, "update", "--input", path, "--expect-sha256", digest(path),
                            "--patch", "-", value={"approve_solutions": [
                                {**decision, "task_id": name, "request_id": task["request_id"],
                                 "source_ref": "user:确认失败重试"}]})
            pm = self.pm_ids["codex"]
            self.assertIn("claim", self.invoke("codex", GRAPH, "task", "--input", path, "--pm-id", pm, code=2)["error"])
            self.invoke("codex", GRAPH, "update", "--input", path, "--expect-sha256", digest(path),
                        "--patch", "-", value={"tasks": {name: {"set": {"state": "RUNNING"}}}}, code=2)
            receipt = prepare()
            receipt_file = self.workspace / (name + "-claim.json")
            receipt_file.write_text(json.dumps(receipt), encoding="utf-8")
            exported = self.invoke("codex", GRAPH, "task", "--input", path, "--pm-id", pm)
            self.assertEqual(("prototype_only", "RUNNING"), (exported["request_scope"], exported["task"]["state"]))
            self.update("codex", self.locate("codex", name), {"set": {"state": "BUILD_VERIFIED"}}, code=2)
            if name == "checkout":
                # 同路径竞争者虽持自己原件的 SHA，公开 update 的 claim 补丁和手工
                # 删掉已占用任务的显式清单都不能替代真正的全池领取。
                rival = self.project / "rival.json"
                other = json.loads(path.read_bytes())
                other["task"].update(id="rival", state="DECLARED")
                other["task"].pop("claim_basis_sha256")
                other["task"].pop("claim_prior_state")
                other["task"].pop("native_creation_host")
                rival.write_text(json.dumps(other), encoding="utf-8")
                expected = digest(rival)
                denied = self.invoke("codex", GRAPH, "update", "--input", rival, "--expect-sha256", expected,
                                     "--patch", "-", value={"tasks": {"rival": {"claim": {"previous_sha256": expected}}}},
                                     code=2)
                self.assertIn("current PM task pool", denied["error"])
                self.assertEqual(expected, digest(rival))
                manifest = self.workspace / "incomplete.json"
                manifest.write_text(json.dumps({"schema_version": 1, "project_root": str(self.project),
                    "records": [{"path": str(rival), "sha256": expected, "execution_roots": {"rival": str(self.project)}}],
                    "capacity": {"configured_writers": 2, "configured_subagents": 2, "host_available_subagents": 2}
                }), encoding="utf-8")
                denied = self.invoke("codex", "lib/dispatch_admission_cli.py", "claim", "--input", manifest,
                                     "--record", rival, "--request-id", task["request_id"], "--task-id", "rival", code=2)
                self.assertIn("current PM task pool", denied["error"])
            receipts.append(receipt_file)
            paths.append(path)

        # 换路径也不能转移本项目请求归属。拒绝后核对新 PM 的空视图和原 PM 的真实领取。
        rival.write_bytes(paths[0].read_bytes())
        other_pm = "codex:" + str(uuid4())

        def reject_registration(original):
            before = digest(original)
            denied = self.invoke("codex", POOL, "register", "--root", self.project, "--pm-id", other_pm,
                                 "--record", original, "--expect-sha256", before, code=2)
            self.assertIn("request ownership overlaps another PM pool", denied["error"])
            view = self.invoke("codex", POOL, "view", "--root", self.project, "--pm-id", other_pm)
            self.assertEqual(([], [], before), (view["tasks"], view["errors"], digest(original)))

        reject_registration(rival)
        denied = self.invoke("codex", GRAPH, "task", "--input", rival, "--pm-id", other_pm, code=2)
        self.assertIn("not registered in this project and PM pool", denied["error"])
        denied = self.invoke("codex", GRAPH, "update", "--input", rival, "--expect-sha256", digest(rival),
                             "--patch", "-", value={"tasks": {"checkout": {"set": {"agent_ref": {
                                 "host": "codex", "agent_id": "unproven-id"}}}}}, code=2)
        self.assertIn("current PM task pool", denied["error"])

        def bind(index, native_id, code=0):
            return self.pool("codex", "bind", "--receipt", receipts[index], "--host", "codex",
                             "--agent-id", native_id, code=code)
        created = self.creation("codex", json.loads(receipts[0].read_bytes()), "xy-uiux")
        native_one = created["agent_ref"]["agent_id"]
        self.assertEqual("read_bound_task", created["next_action"])
        self.assertTrue(created.get("delivery_command"))
        first = bind(0, native_one)
        self.assertFalse("delivery_credential" in first)
        self.assertEqual(first, bind(0, native_one))
        # 相同的真实原件、领取回执及原生 ID 只在最初准入它的 PM 池中幂等。
        reject_registration(paths[0])
        denied = self.invoke("codex", POOL, "bind", "--root", self.project, "--pm-id", other_pm,
                             "--receipt", receipts[0], "--host", "codex", "--agent-id", native_one, code=2)
        self.assertIn("not registered in this project and PM pool", denied["error"])
        self.assertEqual(first, bind(0, native_one))
        with ExitStack() as cleanup:
            imported = PackagedTaskPoolTest()
            cleanup.callback(imported.doCleanups)
            imported.setUp()
            imported.check_unproven_prototype_import(rival, other_pm, receipts[0], native_one)
        self.assertIn("already bound", bind(1, native_one, code=2)["error"])
        second = self.creation("codex", json.loads(receipts[1].read_bytes()), "xy-uiux")
        self.assertNotEqual(first["agent_ref"], second["agent_ref"])
        # 回查、修订和撤回仍落同一个原件；其它已领取的独立任务不被停止或重派。
        self.update("codex", self.locate("codex", "checkout"), {"revise": {
            "set": {"controlled_document_projection": no_document_change(), "goal": "checkout 增加空状态"}, "source": "user:补充空状态"}})
        self.update("codex", self.locate("codex", "settings"), {"withdraw": {"reason": "user:撤回设置页"}})
        self.assertEqual("STOP_REQUESTED", task_in(paths[1])["state"])
        self.update("codex", self.locate("codex", "settings"), {"confirm_stop": {
            "agent_ref": second["agent_ref"], "observed_state": "stopped", "source": "native:停止回执"}})
        self.assertEqual("WITHDRAWN", task_in(paths[1])["state"])
        row = self.locate("codex", "checkout")
        self.assertEqual(("RUNNING", first["agent_ref"], False),
                         (row["state"], row["agent_ref"], row["revision_acknowledged"]))
        # 同一设计实例接收最新范围，按原版号交回结果；另一个实例的撤回不妨碍
        # 本项完成。检查记录可通过自然语言标题恢复到实际绑定及交付态。
        latest = self.invoke("codex", GRAPH, "task", "--input", paths[0], "--pm-id", pm)["task"]
        delivery = {"revision": latest["task_revision"], "agent_ref": first["agent_ref"]}
        ack = self.update("codex", row, {"ack_revision": {**delivery, "delivery_source": "native:投递",
                                                          "ack_source": "native:同实例接收"}})
        self.update("codex", row, {"set": {"state": "BUILD_VERIFIED"},
                                   "revision_result": {**delivery, "source": "native:本版原型核验"}},
                    expected=ack["sha256"])
        completed = self.locate("codex", "checkout")
        self.assertEqual(("BUILD_VERIFIED", first["agent_ref"], True),
                         (completed["state"], completed["agent_ref"], completed["revision_result_recorded"]))

    def check_unproven_prototype_import(self, rival, pm, receipt, native_id):
        # 另一物理项目能登记在途历史，却没有原项目的领取凭据。即使移植回执中的
        # 记录路径，登记也不授予导出和首次绑定权。独立账户、索引和副本均由夹具回收。
        self.pm_ids["codex"] = pm
        copy_path = self.project / rival.name
        original = rival.read_bytes()
        copy_path.write_bytes(original)
        self.pool("codex", "register", "--record", copy_path, "--expect-sha256", digest(copy_path))
        denied = self.invoke("codex", GRAPH, "task", "--input", copy_path, "--pm-id", pm, code=2)
        self.assertIn("recorded admission", denied["error"])
        replay = json.loads(receipt.read_bytes())
        replay["target"]["record"] = str(copy_path)
        replay_path = self.workspace / "replay.json"
        replay_path.write_text(json.dumps(replay))
        denied = self.pool("codex", "bind", "--receipt", replay_path, "--host", "codex",
                           "--agent-id", native_id, code=2)
        self.assertIn("original claim receipt stored for this target", denied["error"])
        self.assertEqual(original, copy_path.read_bytes())

    def test_codex_discussion_recovery_and_revised_result(self):
        host = "codex"
        a = self.register(host, "a", "导出报表", runnable=True)
        row = self.locate(host, "报表")
        claim = self.claim(host, row)
        ref = {"host": host, "agent_id": "fixture-export-worker"}
        self.assertEqual(host, task_in(a)["native_creation_host"])
        managed = {**row, "sha256": claim["claimed_sha256"]}
        self.assertIn("first binding requires", self.update(host, managed, {"set": {"agent_ref": ref}}, code=2)["error"])
        bound = self.creation(host, claim, "xy-backend")
        ref = bound["agent_ref"]

        # 「先讨论通知功能」应保持 A 在跑。用原 init 的生产任务负控证明即使误走建图，
        # 只讨论范围仍拒绝发布；随后重新查询任务池和整个项目/scratch 的真实字节。
        proposal = decisions()
        proposal["standards"]["leaves"] = proposal["standards"]["leaves"][:1]
        proposal["standards"]["required_engineering_rule_ids"] = ["eng-common-005"]
        proposal["tasks"][0]["selected_standards"] = [BUILTIN_ENGINEERING]
        before = project_files(self.workspace)
        rejected = self.invoke(host, GRAPH, "init", "--root", self.project, "--output", self.workspace / "b.json",
                               value={**proposal, "request_scope": "discussion_only"}, code=2)
        self.assertIn("discussion_only", rejected["error"])
        self.assertEqual([], self.pool(host, "view", "--query", "通知")["tasks"])
        self.assertEqual(before, project_files(self.workspace))
        row = self.locate(host, "报表")
        self.assertEqual(("RUNNING", bound["record_sha256"]), (row["state"], row["sha256"]))

        # 先留一份已经送达过的旧版回执，再修改一次。这样负控使用曾经有效的正整数
        # 版号、同一实例和真实通过回读的旧合同，拒绝原因不能只是伪造了零版号。
        first = self.update(host, row, {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "导出报表增加日期"},
                                                  "source": "user:fixture-add-date"}})
        older_version = task_in(a)["task_revision"]
        self.assertEqual(first["sha256"], digest(a))
        previous = self.writer_call(bound, None, "task-refresh")["delivery_command"]
        accepted = self.writer_call(bound, previous, "task-read")
        self.assertEqual(older_version, accepted["task_pack"]["task"]["task_revision"])
        first_ack = self.writer_call(bound, previous, "task-ack", "--revision", older_version,
                                     "--ack-source", "native:fixture-ack-v1")
        revised = self.update(host, row, {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "导出报表增加日期列"},
                                                    "source": "user:fixture-separate-date-column"}},
                              expected=first_ack["record_sha256"])
        version = task_in(a)["task_revision"]
        received = self.invoke(host, GRAPH, "task", "--input", a, "--task-id", row["task_id"])
        self.assertEqual("导出报表增加日期列", received["task"]["goal"])
        self.assertEqual(version, received["task"]["task_revision"])
        completion = {"set": {"state": "BUILD_VERIFIED"}}
        # 旧 SHA 和伪装成当前 SHA 的旧结果都不能覆盖新合同。只有实际同一实例的
        # 新版接收与新版结果一起具备时，原 Writer 结果入口才可以发布。
        self.update(host, row, completion, code=2)
        current = {"revision": version, "agent_ref": ref, "source": "native:fixture-current-build"}
        self.update(host, row, {**completion, "revision_result": current}, expected=revised["sha256"], code=2)
        self.assertEqual(revised["sha256"], digest(a))
        credential = self.writer_call(bound, None, "task-refresh")["delivery_command"]
        accepted = self.writer_call(bound, credential, "task-read")
        self.assertEqual(received, accepted["task_pack"])
        ack = self.writer_call(bound, credential, "task-ack", "--revision", version, "--ack-source", "native:fixture-ack")
        old = {**current, "revision": older_version, "source": "native:fixture-old-build"}
        self.update(host, row, {**completion, "revision_result": old}, expected=ack["record_sha256"], code=2)
        self.assertEqual(ack["record_sha256"], digest(a))
        verification, message = self.verify_writer(bound, credential, accepted)
        self.publish_writer(bound, verification, message)
        self.assertEqual({**current, "source": str(verification)}, task_in(a)["revision_result"])

    def test_claude_withdrawal_keeps_unknown_claim_and_independent_work(self):
        host = "claude"
        a = self.register(host, "a", "导出报表")
        row = self.locate(host, "报表")
        claim = self.claim(host, row)
        receipt = self.workspace / "original-claim.json"
        receipt.write_text(json.dumps(claim), encoding="utf-8")
        b = self.register(host, "b", "修正通知文案", light=True)
        self.register(host, "c", "复用报表输出", owned=task_in(a)["owned_paths"][0])
        self.update(host, row, {"withdraw": {"reason": "用户撤回报表改动"}}, expected=claim["claimed_sha256"])

        # 宿主没有给出创建/停止结果时保留原回执。并行的 B 拿到自己的线程，依赖
        # A 输出路径的 C 仍须等待；即使换进程或只按名称查看也不能把 A 再领一次。
        retained = self.pool(host, "release", "--receipt", receipt, "--outcome", "unknown", *CAPACITY)
        self.assertEqual("retained", retained["status"])
        self.assertEqual("STOP_REQUESTED", task_in(a)["state"])
        before = a.read_bytes()
        withdrawal = self.locate(host, "导出报表")
        blocked = self.update(host, withdrawal, {"confirm_uncreated": {"previous_sha256": claim["previous_sha256"],
                                                                        "outcome": "definitely_not_created"}}, code=2)
        self.assertIn("confirmed native release", blocked["error"])
        admission = self.pool(host, "view", *CAPACITY)["admission"]
        self.assertEqual(1, admission["active_writers"])
        self.assertEqual(["b"], [item["request_id"] for item in admission["candidates"]])
        self.claim(host, self.locate(host, "修正通知"))
        self.assertEqual("RUNNING", task_in(b)["state"])
        self.claim(host, row, code=2)
        self.assertEqual(before, a.read_bytes())
        confirmed = self.creation(host, claim, "xy-backend", refusal=True)
        self.assertEqual("released", confirmed["status"], confirmed)
        self.assertEqual("WITHDRAWN", self.locate(host, "导出报表")["state"])

    def test_antigravity_two_legacy_records_and_pending_withdrawal(self):
        host = "antigravity"
        a = self.register(host, "a", "普通的全量交付")
        b = self.register(host, "b", "普通的小修改", light=True)
        withdrawn = self.register(host, "c", "取消的格式调整")
        row = self.locate(host, "格式调整")
        self.update(host, row, {"withdraw": {"reason": "用户撤回尚未开始的调整"}})
        self.assertEqual("WITHDRAWN", task_in(withdrawn)["state"])
        self.claim(host, self.locate(host, "格式调整"), code=2)
        # 两项原业务任务均不带改版字段。按描述找回、并行领取并通过原入口继续，
        # 不强行给旧合同增加接收回执。撤回或归档第三项只影响第三项。
        for path, title in ((a, "全量交付"), (b, "小修改")):
            self.assertNotIn("task_revision", task_in(path))
            row = self.locate(host, title)
            receipt = self.claim(host, row)
            file = self.workspace / (path.stem + "-receipt.json")
            file.write_text(json.dumps(receipt), encoding="utf-8")
            # 普通 Full 及 Light 同走实包首绑守卫。冒用角色名、改 --host，
            # 或使用无宿主证明的旧 update，均应原样保留 RUNNING 和原件字节。
            for other_host in ("antigravity", "codex"):
                expected = digest(path)
                denied = self.pool(host, "bind", "--host", other_host, "--agent-id", "xy-backend",
                                   "--receipt", file, code=2)
                self.assertIn("AGY" if other_host == "antigravity" else "current PM host", denied["error"])
                denied = self.update(host, row, {"set": {"agent_ref": {"host": other_host,
                                     "agent_id": "xy-backend"}}}, expected=expected, code=2)
                self.assertIn("AGY", denied["error"])
                self.assertEqual(expected, digest(path))
            self.claim(host, self.locate(host, title), code=2)
            self.assertEqual("RUNNING", task_in(path)["state"])
        c_bytes = withdrawn.read_bytes()
        self.pool(host, "archive", "--record", withdrawn, "--expect-sha256", digest(withdrawn))
        self.assertEqual(c_bytes, withdrawn.read_bytes())
        self.assertEqual({"a", "b"}, {item["request_id"] for item in self.pool(host, "view")["tasks"]})

    def test_antigravity_independent_qa_needs_bound_reviewer_and_natural_language_route(self):
        host = "antigravity"
        rules = (self.plugins[host] / "rules/AGENTS.md").read_text(encoding="utf-8")
        # 这里检查用户实际安装后由 AGY 自动加载的入口。其它宿主继续采用原模板。
        for term in ("An ordinary request", "enters xy-workflow", "authorization still applies",
                     "invoke_subagent", "dispatch_marker", "Independent QA requires an actual reviewer",
                     "discussion and explicit maintenance"):
            self.assertIn(term, rules)
        for other in ("codex", "claude"):
            self.assertNotIn("dispatch_marker", (self.plugins[other] / "main-session-context.md").read_text())
        original = self.register(host, "writer", "原始实现", light=True)
        qa = self.workspace / "review.json"
        value = json.loads(original.read_bytes())
        task = value["task"]
        task.pop("controlled_document_projection", None)
        task.update(state="RUNNING", task_type="qa", role="xy-qa")
        row = {"record": str(qa), "task_id": task["id"]}
        for historical_ref in (None, {"host": host, "agent_id": "xy-qa"}):
            if historical_ref:
                task["agent_ref"] = historical_ref
            qa.write_text(json.dumps(value), encoding="utf-8")
            row["sha256"] = digest(qa)
            self.invoke(host, GRAPH, "validate", "--input", qa)
            error = self.update(host, row, {"set": {"state": "QA_PASSED"}}, code=2)
            self.assertIn("native-bound Reviewer", error["error"])
            self.assertEqual(row["sha256"], digest(qa))

    def test_non_antigravity_packages_validate_native_history_without_native_modules(self):
        host = "antigravity"
        original = self.register(host, "history", "已有 AGY 任务", light=True)
        claim = self.claim(host, self.locate(host, "已有 AGY 任务"))
        self.assertIn("dispatch_marker", claim)
        child = self.bind_agy(claim, task_in(original)["role"], self.project).parents[2].name
        before = original.read_bytes()
        value = json.loads(before)
        task = value["task"]

        # 两个独立包仍能核验显式提供的 AGY 原件及父子 UUID，但不能读取 AGY 的在途池。
        modules = ("lib/hosts/antigravity_dispatch.py", "lib/hosts/antigravity_handoff.py",
                   "lib/hosts/antigravity_pool.py")
        for other in ("codex", "claude"):
            with self.subTest(host=other):
                self.assertTrue(all(not (self.plugins[other] / name).exists() for name in modules))
                self.assertEqual("valid", self.invoke(other, GRAPH, "validate", "--input", original)["status"])
                # 不依赖另一宿主的共享索引。即使调用者知道原件及摘要，也不得冒用原 PM。
                denied = self.invoke(other, POOL, "register", "--root", self.project, "--pm-id", self.agy_pm,
                                     "--record", original, "--expect-sha256", digest(original),
                                     "--title", "已有 AGY 任务", code=2)
                self.assertIn("PM identity of the current native host", denied["error"])
                # 改用本端合法 PM 也不能接管已由异端领取的原件，归属以原件中的现有绑定为准。
                foreign = self.pool(other, "register", "--record", original, "--expect-sha256", digest(original),
                                    "--title", "已有 AGY 任务", code=2)
                self.assertIn("active task belongs to another native host", foreign["error"])
                self.assertEqual([], self.pool(other, "view")["tasks"])
                view = self.invoke(other, POOL, "view", "--root", self.project, "--pm-id", self.agy_pm,
                                   "--query", "已有 AGY 任务", code=2)
                self.assertIn("PM identity of the current native host", view["error"])
                row = self.locate(host, "已有 AGY 任务")
                self.assertEqual(("RUNNING", True, child), (row["state"], row["active"], row["agent_ref"]["agent_id"]))
                self.assertEqual(before, original.read_bytes())
                try:
                    task["agent_ref"]["agent_id"] = task["antigravity_claim"]["parent"]
                    original.write_text(json.dumps(value), encoding="utf-8")
                    invalid = self.invoke(other, GRAPH, "validate", "--input", original, code=2)
                    self.assertIn("child conversation UUID", invalid["error"])
                finally:
                    task["agent_ref"]["agent_id"] = child
                    original.write_bytes(before)

    def test_antigravity_app_completes_registered_light_writer_from_the_installed_guide(self):
        host = "antigravity"
        installed = self.plugins[host]
        context_path = "plugins/antigravity/plugin-context.md"
        reference = "platforms/antigravity/references/pm-integration.md"
        self.assertIn(context_path, (installed / "rules/AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn(reference + "#writer-completion", (installed / context_path).read_text(encoding="utf-8"))
        reference_path = installed / reference
        completion = reference_path.read_text(encoding="utf-8").split('<a id="writer-completion"></a>', 1)[1]
        guide = (installed / "skills/xy-workflow/references/dispatch.md").read_text(encoding="utf-8")
        section = guide.split('<a id="light-non-ui-pack"></a>', 1)[1]
        template = section.split("```json\n", 1)[1].split("\n```", 1)[0]
        # 读实际装配的发现入口及当前包提供的规范摘要。这里只替换文档明确标出的槽，
        # 不从测试 fixture 拼任务字段，这样模板缺字段、相对链接或规范路径失效都会暴露。
        relative = json.loads(template)["standards_contract"]["leaves"][0]["path"]
        resource = subprocess.run(["bash", str(installed / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                                   str(installed / "plugins/source_pack.py"), "resource", relative],
                                  cwd=self.project, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(0, resource.returncode, resource.stderr)
        pack = json.loads(template.replace("<rules-sha256>", json.loads(resource.stdout)["sha256"]))
        task = pack["task"]
        task["input_contracts"] = ["测试用户明确委托修复 total([]) 并覆盖回归。"]
        pm = self.agy_pm.split(":")[1]
        start = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"}
        self.agy_log(pm, start, app=True)
        scratch = Path(self.host_delivery(host, GRAPH, "scratch", "--root", self.project,
                                         "--request-id", task["request_id"])["scratch_dir"])
        path = scratch / "total.json"

        def claim(code):
            return self.host_delivery(host, POOL, "claim", "--root", self.project, "--pm-id", self.agy_pm,
                                      "--register", "--record", path, "--request-id", task["request_id"],
                                      "--task-id", task["id"], "--expect-sha256", digest(path), *CAPACITY, code=code)

        self.assertEqual([], pack["approved_gates"])
        path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
        self.assertIn("approvals", claim(2)["error"])
        pack["approved_gates"] = ["requirements_approved"]
        path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
        self.assertEqual("valid", self.invoke(host, GRAPH, "validate", "--input", path)["status"])
        result = claim(0)
        self.assertEqual("claimed", result["status"])
        self.assertRegex(result["dispatch_marker"], r"^XY-WORKFLOW-CLAIM [0-9a-f]{64}$")
        claim_sha = digest(path)
        self.assertEqual("task-pack-ref-v2", task_in(path)["antigravity_claim"]["prompt_format"])

        receipt = scratch / "claim.json"
        receipt.write_text(json.dumps(result), encoding="utf-8")
        handoff = self.host_delivery(host, POOL, "handoff", "--root", self.project,
                                     "--pm-id", self.agy_pm, "--receipt", receipt)
        self.assertEqual(result["target"], handoff["target"])
        self.assertEqual(task["role"], handoff["role"])
        prompt = handoff["prompt"]
        received = self.reference_pack(prompt, self.project)
        self.assertEqual(task["owned_paths"], received["task"]["owned_paths"])
        self.assertEqual(pack["standards_contract"], received["standards_contract"])

        child = str(uuid4())
        marker = result["dispatch_marker"]
        child_start = system(0, f"[Message] timestamp=2026-11-20T10:01:46Z sender={pm} "
                                f"priority=MESSAGE_PRIORITY_HIGH content={prompt}")
        child_log = self.agy_log(child, child_start, app=True).with_name("transcript.jsonl")
        bind = ("bind", "--root", self.project, "--pm-id", self.agy_pm, "--receipt", receipt,
                "--host", host, "--agent-id", child)
        stripped_tag = prompt.replace("\nXY-WORKFLOW-TASK-PACK-REF-V2\n", "\n")
        for invalid in (stripped_tag, marker + "\nImplement all 56 pages.", prompt + "\nAlso implement 56 pages.",
                        prompt.replace("agy-task-pack-", "other-task-pack-")):
            self.agy_parent_log(pm, child_log, marker, task["role"], self.project,
                                app=True, with_steps=True, prompt=invalid)
            self.assertIn("no matching native", self.host_delivery(host, POOL, *bind, code=2)["error"])
            self.assertEqual(claim_sha, digest(path))
        self.agy_parent_log(pm, child_log, marker, task["role"], self.project,
                            app=True, with_steps=True, prompt=prompt)
        bound = self.host_delivery(host, POOL, *bind)

        # Execute the command shown in the installed PM guide, using only the documented slots.
        def recipe(section, fragment, **slots):
            line = next(line for line in section.splitlines() if line.startswith("bash ") and fragment in line)
            for placeholder, value in {"plugin-root": installed, "project-root": self.project, **slots}.items():
                line = line.replace(f"<{placeholder}>", str(value))
            return shlex.split(line)

        observation_link = completion.split("[task pool observation and receipts](", 1)[1].split(")", 1)[0]
        observation_relative, observation_anchor = observation_link.split("#")
        observation_path = (reference_path.parent / observation_relative).resolve()
        self.assertEqual(installed / "platforms/shared/skills/xy-workflow/references/runtime-records.md",
                         observation_path)
        observation = observation_path.read_text(encoding="utf-8").split(f'<a id="{observation_anchor}"></a>', 1)[1]

        def observe(name):
            result_path = scratch / name
            view = recipe(observation, f"{POOL} view", **{
                "host:native-pm-id": self.agy_pm, "query": task["request_id"],
                "request-id-registered-by-current-pm": task["request_id"], "absolute-request-receipt": result_path,
            })
            result = self.host_command(host, view)
            self.assertEqual("observed", result["status"])
            body = result_path.read_bytes()
            self.assertEqual({"path": str(result_path), "sha256": hashlib.sha256(body).hexdigest(), "exit_code": 0},
                             result["receipt"])
            return json.loads(body)

        running = observe("writer-running.json")
        self.assertEqual([], running["errors"])
        self.assertEqual(1, len(running["tasks"]))
        row = running["tasks"][0]
        self.assertEqual((str(path), task["id"], "RUNNING", True, bound["agent_ref"]),
                         (row["record"], row["task_id"], row["state"], row["active"], row["agent_ref"]))

        (self.project / "tests").mkdir()
        (self.project / "src/totals.py").write_text("def total(values):\n    return sum(values)\n", encoding="utf-8")
        (self.project / "tests/test_totals.py").write_text(
            "from unittest import TestCase\nfrom src.totals import total\n\n"
            "class TotalsTest(TestCase):\n"
            "    def test_empty(self):\n        self.assertEqual(0, total([]))\n"
            "    def test_nonempty(self):\n        self.assertEqual(3, total([1, 2]))\n", encoding="utf-8")
        check = task["verification_commands"][0]
        worker_check = subprocess.run([sys.executable, *shlex.split(check)[1:]], cwd=self.project, env=self.env,
                                      capture_output=True, text=True, timeout=30)
        self.assertEqual(0, worker_check.returncode, worker_check.stderr)
        self.assertIn("Ran 2 tests", worker_check.stderr)
        source, evidence, summary = self.agy_writer_evidence(
            path, f"{check} exit {worker_check.returncode} native log ran 2 tests", worker_check.stdout + worker_check.stderr)
        pool_root, = Path(self.env["AWF_TASK_POOL_STATE_HOME"]).glob("projects/*")
        sibling = pool_root / hashlib.sha256(("antigravity:" + str(uuid4())).encode()).hexdigest()
        sibling.mkdir(mode=0o700)
        slots = {"record": path, "request-id": row["request_id"], "task-id": row["task_id"],
                 "bound-child-uuid": child, "native-result-reference": source,
                 "accepted-build-verification-with-log-reference": evidence, "parent-uuid": pm,
                 "record-sha256": row["sha256"]}

        def settle(**changes):
            return recipe(completion, f"{POOL} complete-writer", **{**slots, **changes})

        wrong_pm = settle(**{"parent-uuid": child})
        self.assertIn("child conversation UUID", self.host_command(host, wrong_pm, code=2)["error"])
        stale = settle(**{"record-sha256": claim_sha})
        self.assertIn("fingerprint changed", self.host_command(host, stale, code=2)["error"])
        wrong_id = settle(**{"bound-child-uuid": str(uuid4())})
        self.assertIn("native-bound Writer", self.host_command(host, wrong_id, code=2)["error"])
        missing = settle(**{"accepted-build-verification-with-log-reference": " "})
        self.assertIn("accepted verification", self.host_command(host, missing, code=2)["error"])
        failed = settle()
        failed[failed.index("--verification-exit-code") + 1] = "1"
        self.assertIn("successful verification", self.host_command(host, failed, code=2)["error"])
        self.assertEqual(row["sha256"], digest(path))
        retired = settle(**{"accepted-build-verification-with-log-reference": "attestation without a receipt"})
        self.assertIn("@<verification.json>", self.host_command(host, retired, code=2)["error"])
        self.assertEqual(row["sha256"], digest(path))
        updated = self.host_command(host, settle())
        self.assertEqual(("completed", "BUILD_VERIFIED", False),
                         (updated["status"], updated["state"], updated["active"]))
        self.assertEqual([], list(sibling.iterdir()))
        # 结算仍在故意损坏的旁路作用域存在时完成。完整短回执还要确认没有其它 PM
        # 拥有该请求，所以移除空的故障夹具后，才通过当前指南回读已结算记录。
        sibling.rmdir()
        settled = observe("writer-settled.json")
        self.assertEqual([], settled["errors"])
        self.assertEqual([{**row, "sha256": updated["sha256"], "state": "BUILD_VERIFIED",
                           "active": False, "execution_active": False}],
                         settled["tasks"])
        self.assertEqual([*task["acceptance_evidence"], f"{summary} | Native result: {source}"],
                         task_in(path)["acceptance_evidence"])

    def test_antigravity_full_writer_completion_requires_acknowledged_revision(self):
        host = "antigravity"
        pm_id = self.agy_pm
        pm = pm_id.split(":")[1]
        start = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"}
        self.agy_log(pm, start, app=True)
        request = "full-writer"
        scratch = Path(self.host_delivery(host, GRAPH, "scratch", "--root", self.project,
                                         "--request-id", request)["scratch_dir"])
        record = scratch / "full.json"
        original = graph()
        original.update(request_id=request, active_paths=[], active_semantic_locks=[])
        writer = original["tasks"][0]
        for task in original["tasks"]:
            task["request_id"] = request
        record.write_text(json.dumps(original), encoding="utf-8")
        target = ("--record", record, "--request-id", request, "--task-id", writer["id"])
        claim = self.host_delivery(host, POOL, "claim", "--root", self.project, "--pm-id", pm_id,
                                   *target, "--expect-sha256", digest(record), "--register", *CAPACITY)
        receipt = scratch / "claim.json"
        receipt.write_text(json.dumps(claim), encoding="utf-8")
        handoff = self.host_delivery(host, POOL, "handoff", "--root", self.project,
                                     "--pm-id", pm_id, "--receipt", receipt)
        self.assertEqual(writer["owned_paths"], self.reference_pack(handoff["prompt"], self.project)["task"]["owned_paths"])
        self.bind_agy(claim, writer["role"], self.project, app_receipt=receipt, prompt=handoff["prompt"])
        row = self.locate(host, writer["goal"])
        reference = row["agent_ref"]
        revised = self.update(host, row, {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "Revised Full Writer"},
                                                    "source": "user:current-requirement"}})
        revision = task_in(record)["task_revision"]
        completion = ("complete-writer", "--root", self.project, "--pm-id", pm_id, *target, "--agent-id",
                      reference["agent_id"], "--verification-exit-code", "0", "--source", "native-inbox:current",
                      "--evidence", "current build exit 0 and runnable evidence in native log")
        self.assertIn("acknowledged task revision", self.host_delivery(
            host, POOL, *completion, "--expect-sha256", revised["sha256"], "--revision", revision,
            code=2)["error"])
        proof = {"revision": revision, "agent_ref": reference}
        ack = self.update(host, row, {"ack_revision": {**proof, "delivery_source": "native:delivered",
                                                       "ack_source": "native:acknowledged"}},
                          expected=revised["sha256"])
        latest = ("--expect-sha256", ack["sha256"])
        self.assertIn("acknowledged task revision", self.host_delivery(
            host, POOL, *completion, *latest, "--revision", revision - 1, code=2)["error"])
        source, evidence, _ = self.agy_writer_evidence(record, "revision fixture", "fixture command output")
        completion = (*completion[:-3], source, "--evidence", evidence)
        result = self.host_delivery(host, POOL, *completion, *latest, "--revision", revision)
        self.assertEqual(("BUILD_VERIFIED", False), (result["state"], result["active"]))
        self.assertEqual({**proof, "source": source}, task_in(record)["revision_result"])
        completed = json.loads(record_path(record).read_bytes())
        self.assertEqual(original["approved_gates"], completed["approved_gates"])
        self.assertEqual(original["tasks"][1:], completed["tasks"][1:])

    def agy_writer_evidence(self, record, summary, output):
        # 夹具沿已绑定子会话的实际创建记录追加下一条 Inbox 回报，独立保存各项验证的原始输出。
        task = task_in(record)
        child = task["agent_ref"]["agent_id"]
        parent = task["antigravity_claim"]["parent"]
        trace = self.workspace / "agy-account/.gemini/antigravity/brain" / parent / ".system_generated/logs/transcript_full.jsonl"
        step = json.loads(trace.read_bytes().splitlines()[-1])["step_index"] + 1
        text = "## Build-verify"
        if task.get("task_revision") is not None:
            text += f"\ntask_revision: {task['task_revision']}"
        message = system(step, f"[Message] timestamp=2026-11-20T10:01:47Z sender={child} "
                               f"priority=MESSAGE_PRIORITY_HIGH content={text}")
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(message) + "\n")
        proof = record.with_name("verification.json")
        log = record.with_name("verification.log")
        log.write_text(output, encoding="utf-8")
        checks = [{"command": command, "exit_code": 0, "evidence": {"path": str(log), "sha256": digest(log)}}
                  for command in task["verification_commands"]]
        receipt = {field: task.get(field) for field in ("request_id", "agent_ref", "claim_basis_sha256", "task_revision")}
        receipt.update(schema_version=1, task_id=task["id"], summary=summary, verification=checks)
        proof.write_text(json.dumps(receipt), encoding="utf-8")
        return f"native-inbox:{child}/{step}", "@" + str(proof), f"{summary} | Verification: {proof} SHA-256 {digest(proof)}"

    def agy_log(self, identifier, *events, short_events=None, app=False):
        client = "antigravity" if app else "antigravity-cli"
        location = self.workspace / "agy-account/.gemini" / client / "brain" / identifier / ".system_generated/logs"
        location.mkdir(parents=True, exist_ok=True)
        for name, rows in (("transcript.jsonl", events if short_events is None else short_events),
                           ("transcript_full.jsonl", events)):
            body = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in rows)
            (location / name).write_text(body, encoding="utf-8")
        return location / "transcript_full.jsonl"

    def agy_environment(self):
        # AGY 以操作系统账号目录为宿主日志权威，单改 HOME 无效。测试解释器只替换
        # 本 uid 的账号目录，保证真正的绑定和交付入口均读取同一份隔离的原生事件。
        runtime = self.workspace / "agy-python"
        if not runtime.exists():
            entry = (
                "import os,pwd,runpy,sys\n"
                "lookup = pwd.getpwuid\n"
                "account = list(lookup(os.getuid()))\n"
                f"account[5] = {str(self.workspace / 'agy-account')!r}\n"
                "pwd.getpwuid = lambda uid: pwd.struct_passwd(account) if uid == os.getuid() else lookup(uid)\n"
                "sys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"
            )
            python = shlex.quote(sys.executable)
            runtime.write_text("#!/usr/bin/env bash\nflags=()\nwhile (($#)); do\n  case \"$1\" in\n"
                               "    */plugins/source_pack.py)\n"
                               f"      exec {python} \"${{flags[@]}}\" -c {shlex.quote(entry)} \"$@\" ;;\n"
                               '    -c|-m) break ;;\n  esac\n  flags+=("$1")\n  shift\ndone\n'
                               f"exec {python} \"${{flags[@]}}\" \"$@\"\n", encoding="utf-8")
            runtime.chmod(0o700)
        return {**self.env, "AGENT_WORKFLOW_PYTHON": str(runtime)}

    def host_delivery(self, host, helper, *args, code=0):
        plugin = self.plugins[host]
        command = ["bash", str(plugin / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                   str(plugin / "plugins/source_pack.py"), "helper", "--project", str(self.project),
                   helper, *map(str, args)]
        return self.host_command(host, command, code=code)

    def host_command(self, host, command, *, code=0):
        env = self.agy_environment() if host == "antigravity" else self.env
        result = subprocess.run(command, cwd=self.project, env=env, text=True, capture_output=True, timeout=45)
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout if code == 0 else result.stderr)

    def claim_agy_design(self):
        from tests.harness.integration.test_plugin_workflow_contract import visual_request

        host = "antigravity"
        example, _ = visual_request("UI-Page")
        task = example["tasks"][0]
        task.update(workflow_level="Light", state="DECLARED", blocks=[], goal="设计设置页",
                    input_contracts=["已确认的页面需求"], output_contracts=["设置原型"],
                    verification_commands=["检查原型页面"], acceptance_evidence=["静态核验"])
        page = self.project / task["owned_paths"][0]
        if not page.exists():
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text("<main></main>", encoding="utf-8")
        pack = {key: example[key] for key in ("schema_version", "standards_contract", "ui_contract")}
        pack.update(task=task, request_scope="prototype_only", approved_gates=["requirements_approved"])
        scratch = Path(self.host_delivery(host, GRAPH, "scratch", "--root", self.project,
                                          "--request-id", task["request_id"])["scratch_dir"])
        path = scratch / "design-pack.json"
        path.write_text(json.dumps(pack), encoding="utf-8")
        arguments = ("--register", "--title", task["goal"], "--record", path,
                     "--task-id", task["id"], "--request-id", task["request_id"],
                     "--expect-sha256", digest(path), *CAPACITY)
        claim = self.host_delivery(host, POOL, "claim", "--root", self.project, "--pm-id", self.agy_pm, *arguments)
        child = self.bind_agy(claim, task["role"], self.project, app_receipt=scratch / "claim.json")
        self.assertEqual(child.parents[2].name, task_in(path)["agent_ref"]["agent_id"])
        return path, child

    def bind_agy(self, claim, role, execution_root, *, app_receipt=None, prompt=None):
        marker = claim["dispatch_marker"]
        pm, child = self.agy_pm.split(":")[1], str(uuid4())
        receipt_path = app_receipt if app_receipt is not None else self.workspace / (child + "-claim.json")
        if not receipt_path.exists():
            receipt_path.write_text(json.dumps(claim), encoding="utf-8")
        if prompt is None:
            prompt = self.pool("antigravity", "handoff", "--receipt", receipt_path)["prompt"]
        self.assertEqual(role, self.reference_pack(prompt, execution_root)["task"]["role"])
        start = system(0, f"[Message] timestamp=2026-11-20T10:01:46Z sender={pm} "
                          f"priority=MESSAGE_PRIORITY_HIGH content={prompt}")
        log = self.agy_log(child, start, app=app_receipt is not None)
        self.agy_parent_log(pm, log, marker, role, execution_root, app=app_receipt is not None,
                            with_steps=app_receipt is not None, prompt=prompt)
        bound = self.host_delivery("antigravity", POOL, "bind", "--root", self.project, "--pm-id", self.agy_pm,
                                   "--receipt", receipt_path, "--host", "antigravity", "--agent-id", child)
        self.assertEqual({"host": "antigravity", "agent_id": child}, bound["agent_ref"])
        return log

    def reference_pack(self, prompt, workspace):
        _, label, location, checksum, _ = prompt.splitlines()
        self.assertEqual("XY-WORKFLOW-TASK-PACK-REF-V2", label)
        path = Path(location.removeprefix("Path: "))
        self.assertEqual(workspace / ".awf/agy-requests", path.parent.parent)
        self.assertEqual("SHA-256: " + digest(path), checksum)
        return json.loads(path.read_bytes())

    def agy_parent_log(self, pm, child_log, marker, role, execution_root, *, app=False, with_steps=False,
                       prompt=None):
        receipt = {"conversationId": child_log.parents[2].name,
                   "logAbsoluteUri": child_log.with_name("transcript.jsonl").as_uri(),
                   "workspaceUris": [execution_root.as_uri()]}
        start = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"}
        calls = [{"name": "invoke_subagent", "args": {"TypeName": role, "Prompt": marker if prompt is None else prompt}}]
        request = {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": calls}
        results = []
        timestamps = ""
        if with_steps:
            calls[:0] = [
                {"name": "update_focus", "args": {"focus": "派发实现者"}},
                {"name": "update_steps", "args": {"steps": [{"status": "in_progress", "title": "派发实现者"}]}},
            ]
            timestamps = "Created At: 2026-11-23T10:57:46+08:00\nCompleted At: 2026-11-23T10:57:48+08:00\n" * 2
            results.extend({"step_index": index, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                            "content": timestamps + "OK"} for index in (2, 3))
        results.append({"step_index": 2 + len(results), "source": "MODEL", "type": "GENERIC", "status": "DONE",
                        "content": timestamps + "Created the following subagent:\n" + json.dumps(receipt)
                        + "\nThe subagent will send you a message when it has completed its task or requires guidance. "
                          "There is no need to poll for its response."})
        short_calls = [{**call, "args": {key: json.dumps(value) for key, value in call["args"].items()}} for call in calls]
        return self.agy_log(pm, start, request, *results, app=app,
                            short_events=[start, {**request, "tool_calls": short_calls}, *results])

    def test_antigravity_first_bind_requires_same_client_receipt(self):
        host = "antigravity"
        pm, child = self.agy_pm.split(":")[1], str(uuid4())
        path = self.register(host, "changes", "修正", light=True, owned="src/fixture.txt")
        claim = self.claim(host, self.locate(host, "修正"))
        marker = claim["dispatch_marker"]
        claimed = path.read_bytes()
        scratch = self.invoke(host, GRAPH, "scratch", "--root", self.project, "--request-id", "changes")
        receipt = Path(scratch["scratch_dir"]) / "claim.json"
        receipt.write_text(json.dumps(claim), encoding="utf-8")
        prompt = self.pool(host, "handoff", "--receipt", receipt)["prompt"]
        child_start = {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
                       "content": f"\n<SYSTEM_MESSAGE>\n[Message] timestamp=2026-11-20T10:01:46Z sender={pm} "
                                  f"priority=MESSAGE_PRIORITY_HIGH content={prompt}\n</SYSTEM_MESSAGE>"}
        app_child = self.agy_log(child, child_start, app=True).with_name("transcript.jsonl")
        cli_child = self.agy_log(child, child_start)

        def dispatch(log, *, app=False):
            return self.agy_parent_log(pm, log, marker, "xy-backend", self.project,
                                       app=app, with_steps=app, prompt=prompt)

        cli_parent = dispatch(cli_child)

        def bind(code=0):
            return self.host_delivery(host, POOL, "bind", "--root", self.project, "--pm-id", self.agy_pm,
                                      "--receipt", receipt, "--host", host, "--agent-id", child, code=code)

        dispatch(app_child)
        self.assertIn("no matching native", bind(code=2)["error"])
        self.assertEqual(claimed, path.read_bytes())

        dispatch(app_child, app=True)
        self.assertIn("both App and CLI", bind(code=2)["error"])
        self.assertEqual(claimed, path.read_bytes())

        shutil.rmtree(cli_parent.parents[3])
        bound = bind()
        self.assertEqual({"host": host, "agent_id": child}, bound["agent_ref"])
        self.assertEqual(bound["agent_ref"], task_in(path)["agent_ref"])

    def test_antigravity_binds_revised_withdrawn_claim_only_to_stop_its_child(self):
        host = "antigravity"
        request = "revise-before-stop"
        pm, child = self.agy_pm.split(":")[1], str(uuid4())
        owned = "src/fixture.txt"
        path = self.register(host, request, "Original scope", light=True, owned=owned)
        old_row = self.locate(host, request)
        claim = self.claim(host, old_row)
        marker = claim["dispatch_marker"]
        scratch = self.invoke(host, GRAPH, "scratch", "--root", self.project, "--request-id", request)
        receipt = Path(scratch["scratch_dir"]) / "claim.json"
        receipt.write_text(json.dumps(claim), encoding="utf-8")
        prompt = self.pool(host, "handoff", "--receipt", receipt)["prompt"]
        start = {
            "step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
            "content": f"\n<SYSTEM_MESSAGE>\n[Message] timestamp=2026-11-20T10:01:46Z sender={pm} "
                       f"priority=MESSAGE_PRIORITY_HIGH content={prompt}\n</SYSTEM_MESSAGE>",
        }
        child_log = self.agy_log(child, start, app=True).with_name("transcript.jsonl")

        def dispatch(workspace):
            return self.agy_parent_log(pm, child_log, marker, "xy-backend", workspace,
                                       app=True, prompt=prompt).with_name("transcript.jsonl")

        bind = ("bind", "--root", self.project, "--pm-id", self.agy_pm, "--receipt", receipt,
                "--host", host, "--agent-id", child)
        dispatch(self.project)
        running = self.locate(host, request)
        revised = self.update(host, running, {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "Revised scope"},
                                                         "source": "user:change-before-binding"}})
        self.assertIn("task pack changed", self.host_delivery(host, POOL, *bind, code=2)["error"])
        self.assertEqual(revised["sha256"], digest(path))

        stopped = self.update(host, running, {"withdraw": {"reason": "user:withdraw-revised-task"}},
                              expected=revised["sha256"])
        row = self.locate(host, request)
        self.assertEqual(("STOP_REQUESTED", True, stopped["sha256"]), (row["state"], row["active"], row["sha256"]))
        dispatch(self.workspace)
        self.assertIn("no matching native", self.host_delivery(host, POOL, *bind, code=2)["error"])
        self.assertEqual(stopped["sha256"], digest(path))

        dispatch(self.project)
        bound = self.host_delivery(host, POOL, *bind)
        reference = {"host": host, "agent_id": child}
        self.assertEqual(reference, bound["agent_ref"])
        row = self.locate(host, request)
        self.assertEqual(("STOP_REQUESTED", True, bound["sha256"]), (row["state"], row["active"], row["sha256"]))

        self.update(host, row, {"confirm_stop": {"agent_ref": reference, "observed_state": "stopped",
                                                 "source": "native:stop-receipt"}})
        row = self.locate(host, request)
        self.assertEqual(("WITHDRAWN", False, reference), (row["state"], row["active"], row["agent_ref"]))

    def test_antigravity_full_graph_design_uses_its_task_request(self):
        from tests.harness.integration.test_plugin_workflow_contract import visual_request
        from tests.prototype.test_prototype_workspace import bind_requirement_documents, write_valid_project

        self.project = write_valid_project(self.workspace / "multi-request")
        bind_requirement_documents(self.project)
        graph, _ = visual_request("UI-Page")
        first = graph["tasks"][0]
        first.update(state="DECLARED", blocks=[], goal="更新本任务原型",
                     input_contracts=["只使用此任务的页面范围"], output_contracts=["交付当前 HTML"],
                     verification_commands=["静态核验当前原型"], acceptance_evidence=["页面静态验证通过"])
        other = copy.deepcopy(first)
        page = self.project / first["owned_paths"][0]
        sibling = page.with_name("profile.html")
        sibling.write_bytes(page.read_bytes())
        other.update(id="profile", agent_alias="profile", request_id="req-profile",
                     owned_paths=[sibling.relative_to(self.project).as_posix()])
        for document in other["controlled_document_access"]["documents"]:
            document["applies_to"] = other["owned_paths"]
        graph.update(request_id=first["request_id"], tasks=[other, first])
        record = self.project / "design-graph.json"
        record.write_text(json.dumps(graph), encoding="utf-8")
        # 即使图首请求与本次任务不同，具体页仍由这次设计任务原件限定。
        claim = self.pool("antigravity", "claim", "--register", "--record", record, "--request-id", other["request_id"],
                          "--task-id", other["id"], "--expect-sha256", digest(record), *CAPACITY)
        child = self.bind_agy(claim, "xy-uiux", self.project)
        bound = self.locate("antigravity", other["request_id"])
        self.assertEqual(child.parents[2].name, bound["agent_ref"]["agent_id"])
        self.assertEqual(other["owned_paths"], next(task["owned_paths"] for task in
                         json.loads(record_path(record).read_bytes())["tasks"] if task["id"] == other["id"]))

    def assert_review_link(self, opened):
        url = urlsplit(opened["review_url"])
        self.assertEqual(("http", "127.0.0.1", ""), (url.scheme, url.hostname, url.fragment))
        client = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
        try:
            client.request("GET", url.path, headers={"Sec-Fetch-Mode": "navigate",
                           "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none"})
            response = client.getresponse()
            self.assertEqual(200, response.status)
            self.assertIn(b'id="prototype-review-data"', response.read())
        finally:
            client.close()

    def test_antigravity_packaged_design_delivers_statically_verified_html_without_review(self):
        from tests.prototype.test_prototype_workspace import PROTOTYPE_RELATIVE, bind_requirement_documents, write_valid_project

        host = "antigravity"
        self.project = write_valid_project(self.workspace / "AGY design")
        bind_requirement_documents(self.project)
        (self.project / PROTOTYPE_RELATIVE / "index.html").unlink()
        record, child = self.claim_agy_design()
        task = task_in(record)
        relative, = task["owned_paths"]
        page = self.project / relative
        before = page.read_bytes()
        static = (".", PROTOTYPE_RELATIVE, "--standalone", "--adapter", "project.yaml", "--page", page.name, "--json")
        evidence = self.host_delivery(host, PROTOTYPE, *static)
        self.assertEqual([relative], [item["path"] for item in evidence["pages"]])
        fingerprint = evidence["pages"][0]["dependency_fingerprint"]
        self.assertRegex(fingerprint, r"^[a-f0-9]{64}$")

        original = record_path(record).read_bytes()
        # 导出工件可覆盖原有的普通交接包，但其另一个输入不能借 --output 覆盖本原件。
        export_source = record.with_name("another-source.json")
        export_source.write_text(json.dumps(graph()), encoding="utf-8")
        self.host_delivery(host, GRAPH, "task", "--root", self.project, "--input", export_source,
                           "--task-id", task_in(export_source)["id"], "--output", record,
                           "--expect-sha256", digest(record), code=2)
        self.assertEqual(original, record_path(record).read_bytes())

        view = ("view", "--root", self.project, "--pm-id", self.agy_pm, "--query", task["request_id"])
        row, = self.host_delivery(host, POOL, *view)["tasks"]
        accepted = f"原生设计实例静态通过 {relative}，exit 0，dependency_fingerprint={fingerprint}"
        source, receipt, summary = self.agy_writer_evidence(record, accepted, json.dumps(evidence))
        updated = self.host_delivery(host, POOL, "complete-writer", "--root", self.project,
                                     "--pm-id", self.agy_pm, "--record", record, "--request-id", row["request_id"],
                                     "--task-id", row["task_id"], "--expect-sha256", row["sha256"],
                                     "--agent-id", row["agent_ref"]["agent_id"], "--verification-exit-code", "0",
                                     "--source", source, "--evidence", receipt)
        self.assertEqual([{**row, "sha256": updated["sha256"], "state": "BUILD_VERIFIED",
                           "active": False, "execution_active": False}],
                         self.host_delivery(host, POOL, *view)["tasks"])
        self.assertEqual([*task["acceptance_evidence"], f"{summary} | Native result: {source}"],
                         task_in(record)["acceptance_evidence"])
        patch = record.with_name("writer-result.json")
        patch.write_text("retained verification attachment", encoding="utf-8")
        self.assertEqual(evidence, self.host_delivery(host, PROTOTYPE, *static,
                         "--expect", f"{page.name}={fingerprint}"))
        with urlopen(page.as_uri()) as original:
            self.assertEqual(before, original.read())
        self.assertFalse((page.parent / ".xy-prototype-entry").exists())
        cleanup = ("cleanup-scratch", "--root", self.project, "--request-id", task["request_id"])
        result = self.host_delivery(host, GRAPH, *cleanup, "--dry-run", code=2)
        self.assertIn("registered request scratch", result["error"])
        scoped = (*cleanup, "--pm-id", self.agy_pm)
        result = self.host_delivery(host, GRAPH, *scoped, "--dry-run", code=2)
        self.assertIn("before accepted instances are retired", result["error"])

        native_log = record.with_name("native-end.log")
        native_log.write_text("fixture native result preserved and exact instance stopped")
        proof = record.with_name("preserved.json")
        evidence = {"path": str(native_log), "sha256": digest(native_log)}
        proof.write_text(json.dumps([evidence]))
        scope = ("--root", self.project, "--pm-id", self.agy_pm, "--request-id", task["request_id"])
        plan = self.host_delivery(host, POOL, "closeout", *scope, "--preservation", proof)
        target, = plan["targets"]
        terminal = record.with_name("terminal.json")
        terminal.write_text(json.dumps({"schema_version": 1, "agent_ref": target["agent_ref"], "outcome": "stopped",
                                        "native_evidence": evidence, "preservation": plan["preservation"]}))
        finished = self.host_delivery(host, POOL, "finish-closeout", *scope, "--record", record,
                                      "--task-id", task["id"], "--expect-sha256", target["sha256"],
                                      "--evidence", terminal)
        self.assertEqual(("stopped", "skipped", 0), (finished["status"], finished["cleanup"]["status"],
                                                     finished["cleanup"]["removed_files"]))
        self.assertEqual("retained verification attachment", patch.read_text())
        self.assertTrue(native_log.is_file() and proof.is_file() and terminal.is_file())
        self.assertEqual(finished["sha256"], digest(record))


    def test_codex_and_claude_packaged_prototype_delivery_serves_the_page_and_stops(self):
        from tests.prototype.test_prototype_workspace import PROTOTYPE_RELATIVE, bind_requirement_documents, write_valid_project

        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.project = write_valid_project(self.workspace / host)
                plan, _ = bind_requirement_documents(self.project)
                page = self.project / PROTOTYPE_RELATIVE / "settings.html"
                relative = page.relative_to(self.project).as_posix()
                request = "req-design"
                # 按真实 CLI 的测试入口选择专用状态目录，不解析或访问实际账户的默认数据。
                data_dir = self.workspace / (host + "-prototype-reviews")
                data_dir.mkdir(mode=0o700)

                def feedback(action, *options):
                    return self.host_delivery(host, FEEDBACK, action, "--root", self.project,
                                              "--data-dir", data_dir, *options)

                selected = ("--adapter", "project.yaml", "--pages", relative)
                identity = ("--request-id", request)
                review = (*selected, "--plan", plan.relative_to(self.project), *identity)
                self.assertEqual("prepared", feedback("prepare-delivery", *selected)["status"])
                self.assertTrue((page.parent / ".xy-prototype-entry/entry.js").is_file())
                self.assertIn('data-xy-delivery-entry="1"', page.read_text(encoding="utf-8"))
                opened = feedback("open", *review)
                try:
                    self.assertEqual(("ready", request, [page.as_uri()]),
                                     (opened["status"], opened["request_id"], opened["delivery_urls"]))
                    self.assertEqual(page.as_uri(), opened["delivery_url"])
                    self.assert_review_link(opened)
                    state = feedback("status", *identity)
                    self.assertEqual(("ready", opened["review_id"]), (state["status"], state["review_id"]))
                    self.assertEqual("stopped", feedback("stop", *identity)["status"])
                    self.assertEqual("stopped", feedback("status", *identity)["status"])
                finally:
                    # 即使 HTTP 断言失败，夹具所有者仍回收刚创建的本机进程。
                    self.invoke(host, FEEDBACK, "stop", "--root", self.project, "--data-dir", data_dir, *identity)

    def accept_host_candidate(self, host, graph, graph_path, scratch, execution_root, qa_handoff=None):
        from tests.harness.qa.acceptance_fixtures import project_check, rows
        from tests.harness.qa.test_foundation_qa import handoff as review
        from tests.harness.qa.test_qa_handoff import handoff_ref

        graph_path.write_text(json.dumps(graph), encoding="utf-8")
        options = ("--register", "--record", graph_path, "--request-id", graph["request_id"],
                   "--task-id", "qa", "--expect-sha256", digest(graph_path), *CAPACITY)
        claim = self.pool(host, "claim", *options)
        if host == "antigravity":
            reviewer = self.bind_agy(claim, "xy-qa", execution_root)
            reviewer_id = reviewer.parents[2].name
        else:
            reviewer = self.creation(host, claim, "xy-qa", child_workspace=execution_root)
            reviewer_id = reviewer["agent_ref"]["agent_id"]
        qa_pack = scratch / "qa-pack.json"
        self.invoke(host, GRAPH, "task", "--input", graph_path, "--task-id", "qa",
                    "--output", qa_pack, "--expect-sha256", "missing")
        body = qa_pack.read_bytes()
        pack = json.loads(body)
        self.assertEqual({"host": host, "agent_id": reviewer_id}, pack["task"]["agent_ref"])
        # 主机间不共享 Reviewer 身份或日志。由当前绑定实例执行组合检查，核对导出包与
        # 签收字节一致，再用同一条真实封存运行覆盖候选中的两个 Writer。
        check, = pack["task"]["verification_commands"]
        command = check["run"]
        if host == "antigravity":
            run = self.host_delivery(host, "lib/delivery/qa_handoff_cli.py", "run-verification",
                                     "--record", graph_path, "--task-pack", qa_pack,
                                     "--task-pack-sha256", digest(qa_pack), "--pm-id", self.agy_pm,
                                     "--agent-id", reviewer_id, "--check-command", command)
        else:
            credential = reviewer.get("delivery_credential")
            read = self.writer_call(reviewer, credential, "task-read")
            self.assertEqual(("verified", digest(qa_pack)), (read["status"], read["pack_sha256"]))
            run = self.writer_call(reviewer, credential, "run-verification", "--check-command", command)
        self.assertEqual(("passed", 0), (run["status"], run["exit_code"]), run)
        if qa_handoff is None:
            qa_handoff = review(pack, body, include_runs=False)
        else:
            qa_handoff["handoff_ref"] = handoff_ref(pack, body)
        ref = run["evidence"]
        qa_handoff["review_details"] = {
            **project_check(pack, self.project), "findings": [],
            "verification": [{"command": command, "exit_code": run["exit_code"],
                              "log_ref": f"verification-run:{ref['path']}@{ref['sha256']}"}],
            "acceptance": [row for item in pack["acceptance_targets"] for row in rows(item, ref)],
        }
        handoff = scratch / "qa-handoff.json"
        handoff.write_text(json.dumps(qa_handoff), encoding="utf-8")
        accepted = {"task_pack": {"path": str(qa_pack), "sha256": digest(qa_pack)},
                    "handoff": {"path": str(handoff), "sha256": digest(handoff)}}
        original = self.stored_record(host, graph_path)
        self.invoke(host, GRAPH, "update", "--input", graph_path, "--expect-sha256", digest(original),
                    "--patch", "-", value={"tasks": {"qa": {"accept_request": accepted}}})
        current = json.loads(original.read_bytes())
        qa = next(task for task in current["tasks"] if task["id"] == "qa")
        self.assertEqual(("QA_PASSED", accepted["task_pack"]), (qa["state"], qa["request_receipt"]["task_pack"]))
        return current, qa

    def test_packaged_pm_fast_forwards_only_the_approved_reviewed_candidate(self):
        from lib.delivery.worktree_cli import git, head
        from tests.harness.delivery.test_worktree_delivery import GitDeliveryTest

        for host in self.plugins:
            with self.subTest(host=host):
                # 复用真实工作树、组合验证及 QA 导出/接收夹具，每个宿主各交付一次。
                candidate = GitDeliveryTest()
                self.addCleanup(candidate.doCleanups)
                candidate.setUp(pending_qa=True, adapter="project.yaml")
                self.project = candidate.repo
                request = candidate.graph["request_id"]
                scratch = Path(self.invoke(host, GRAPH, "scratch", "--root", self.project,
                                           "--request-id", request)["scratch_dir"])
                path = scratch / "delivery.json"
                candidate.graph.update(active_paths=[], active_semantic_locks=[], capacity=2)
                check = shlex.join([sys.executable, "-B", "-c",
                                    "from src.a import a; from src.b import b; assert a == b == 1"])
                candidate.qa_task["verification_commands"] = [{"run": check, "expected": "exit 0"}]
                current, qa = self.accept_host_candidate(host, candidate.graph, scratch / "graph.json", scratch,
                                                         candidate.integration, candidate.payload["qa_handoff"])
                candidate.payload.update(task_graph=current, qa_task_pack=qa["request_receipt"]["task_pack"]["path"])
                reviewer_id = qa["agent_ref"]["agent_id"]

                def invoke(action, payload, *, pm_id=None, code=0):
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    options = ["--repo", self.project, "--config", candidate.config.relative_to(self.project),
                               "--input", path]
                    if host == "antigravity":
                        options += ["--pm-id", pm_id or self.agy_pm, "--expect-sha256", digest(path)]
                    return self.host_delivery(host, WORKTREE, action, *options, code=code)

                self.assertNotEqual(candidate.tip, candidate.base)
                if host == "antigravity":
                    for outside_pm in (str(uuid4()), reviewer_id):
                        result = invoke("merge", candidate.payload, pm_id=f"antigravity:{outside_pm}", code=2)
                        self.assertIn("registered request graph", result["error"])
                    substitute = copy.deepcopy(candidate.payload)
                    substitute["task_graph"]["approved_gates"].append("unregistered")
                    self.assertIn("differs from the current registered original",
                                  invoke("merge", substitute, code=2)["error"])
                    self.assertEqual(candidate.base, head(self.project))
                for field in ("authorization", "qa_handoff"):
                    invalid = copy.deepcopy(candidate.payload)
                    if field == "authorization":
                        invalid[field]["head_revision"] = candidate.base
                        expected_error = "merge authorization is missing or stale"
                    else:
                        invalid[field]["audit_result"] = "FAIL"
                        invalid[field]["review_details"] = {"verification": [], "findings": [{
                            "severity": "P1", "blocking": True, "owner_role": "pm",
                            "detail": "候选未满足适用规则", "evidence_refs": ["diff:" + candidate.base],
                            "next_step": "修复后再次审查当前候选",
                        }]}
                        invalid[field]["standards_policy_coverage"]["rule_checks"][0]["disposition"] = "fail"
                        expected_error = "QA FAIL blocks delivery"
                    for action in ("merge-ready", "merge"):
                        with self.subTest(host=host, defect=field, action=action):
                            self.assertIn(expected_error, invoke(action, invalid, code=2)["error"])
                            self.assertEqual(candidate.base, head(self.project))
                self.assertEqual("merge_ready", invoke("merge-ready", candidate.payload)["status"])
                self.assertEqual(candidate.base, head(self.project))
                result = invoke("merge", candidate.payload)
                self.assertEqual("merged", result["status"])
                self.assertFalse(result["pushed"])
                self.assertEqual(candidate.tip, head(self.project))
                self.assertEqual(candidate.base, git(self.project, "merge-base", candidate.base, "HEAD").decode().strip())
                self.assertEqual("b = 1\n", (self.project / "src/b.py").read_text())
