"""AGY 项目内原件、持久领取和连续原生交接的 CLI 回归。"""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.task_graph import records
from lib.harness.dispatch import task_pool, pool_cli as task_pool_cli
from lib.hosts import antigravity_dispatch, antigravity_pool
from tests.harness.hosts.test_antigravity_progress import step, system
from tests.harness.task_graph.test_task_graph_records import graph


class NativeDispatchHandoffTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))
        work = Path(directory).resolve()
        self.root, state, self.app = (work / name for name in ("project", "state", "app"))
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/one").touch()
        (self.root / "src/staff").touch()
        state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}))
        # 源码夹具使用自己的模块和临时项目，不能借外层验证器的实装包根读取规范。
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        self.enterContext(patch.object(task_pool_cli, "packaged_host", return_value="antigravity"))
        self.enterContext(patch.object(antigravity_dispatch, "_brain_roots", return_value=(self.app, work / "cli")))
        self.parent, self.first_id, self.second_id = (str(uuid4()) for _ in range(3))
        self.pm = "antigravity:" + self.parent
        source = graph()
        source.update(active_paths=[], active_semantic_locks=[])
        first = source["tasks"][0]
        second = deepcopy(first)
        second.update(id="staff", agent_alias="staff-backend", owned_paths=["src/staff"], semantic_locks=[])
        for document in second["controlled_document_access"]["documents"]:
            document["applies_to"] = second["owned_paths"]
        source["tasks"].append(second)
        self.record = self.root / "graph.json"
        self.record.write_text(json.dumps(source), encoding="utf-8")
        self.scope = ["--root", str(self.root), "--pm-id", self.pm, "--record", str(self.record),
                      "--request-id", first["request_id"]]

    def call(self, *args, code=0, command="agy-dispatch"):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = task_pool_cli.main([command, *self.scope, *args])
        self.assertEqual(code, actual, err.getvalue() or out.getvalue())
        return json.loads((err if code else out).getvalue())

    def next_task(self, identifier, sha, slots):
        return ["--task-id", identifier, "--expect-sha256", sha, "--configured-subagents", "2",
                "--configured-writers", "2", "--host-available-subagents", str(slots)]

    def first(self):
        return self.call("--register", *self.next_task("api", records.digest(self.record.read_bytes()), 2))

    def native_event(self, result, child):
        handoff = result["handoff"]
        log = Path(".system_generated/logs/transcript.jsonl")
        receipt = {"conversationId": child, "logAbsoluteUri": (self.app / child / log).as_uri(),
                   "workspaceUris": [self.root.as_uri()]}
        create = {"name": "invoke_subagent", "args": {"Prompt": handoff["prompt"], "TypeName": handoff["role"]}}
        events = [
            {"step_index": 10, "type": "PLANNER_RESPONSE", "tool_calls": [create]},
            {"step_index": 11, "type": "GENERIC", "content": "Created the following subagent:\n" + json.dumps(receipt)
             + "\nThe subagent will send you a message when it has completed its task or requires guidance. "
               "There is no need to poll for its response."},
        ]
        parent_log = self.app / self.parent / log.with_name("transcript_full.jsonl")
        parent_log.parent.mkdir(parents=True, exist_ok=True)
        parent_log.write_text("".join(json.dumps(dict(event, status="DONE", source="MODEL")) + "\n"
                                      for event in events), encoding="utf-8")

    def tasks(self):
        return {task["id"]: task for task in json.loads(records.read_record(self.record))["tasks"]}

    def test_two_active_writers_bind_from_their_own_native_receipts(self):
        first = self.first()
        self.assertEqual(first["claim"], self.call("--task-id", "api", command="claim-receipt"))
        self.native_event(first, self.first_id)
        second = self.call("--bind-task-id", "api", "--agent-id", self.first_id,
                           *self.next_task("staff", first["handoff"]["sha256"], 1))
        self.assertEqual(second["bound"]["sha256"], second["claim"]["previous_sha256"])
        for identifier, result in (("api", first), ("staff", second)):
            prompt = result["handoff"]["prompt"]
            marker, _, locator, fingerprint = prompt.splitlines()[:4]
            self.assertEqual(result["claim"]["dispatch_marker"], marker)
            body = records.read_record(Path(locator.removeprefix("Path: ")))
            self.assertEqual("SHA-256: " + records.digest(body), fingerprint)
            pack = records.decode(body)
            task = pack["task"]
            self.assertEqual(2, pack["schema_version"])
            self.assertEqual((identifier, "RUNNING", "fresh", "handoff_only"),
                             (task["id"], task["state"], task["instance_policy"], task["context_policy"]))
        self.assertNotEqual(first["claim"]["dispatch_marker"], second["claim"]["dispatch_marker"])
        self.native_event(second, self.second_id)
        bind = ("--bind-task-id", "staff", "--agent-id", self.second_id)
        finished = self.call(*bind)
        self.assertEqual(finished, self.call(*bind))
        self.assertEqual({"api": ("RUNNING", self.first_id), "staff": ("RUNNING", self.second_id)},
                         {key: (row["state"], row["agent_ref"]["agent_id"]) for key, row in self.tasks().items()})
        arguments = ("--task-id", "staff", "--agent-id", self.second_id,
                     "--expect-sha256", finished["bound"]["sha256"], "--verification-exit-code", "0",
                     "--source", "fixture:native-result", "--evidence", "fixture build passed")
        original = self.record.read_bytes()
        pending = self.call(*arguments, command="complete-writer", code=2)
        self.assertIn("native startup transcript", pending["error"])
        prompt = second["handoff"]["prompt"]
        startup = system(0, f"[Message] timestamp=2026-12-02T10:08:16+08:00 sender={self.parent} "
                         f"priority=MESSAGE_PRIORITY_HIGH content={prompt}")
        child_log = self.app / self.second_id / antigravity_dispatch._FULL_LOG
        child_log.parent.mkdir(parents=True)
        child_log.write_text(json.dumps(startup) + "\n", encoding="utf-8")
        denied = self.call(*arguments, command="complete-writer", code=2)
        self.assertIn("native result from this bound child", denied["error"])
        self.assertEqual(original, self.record.read_bytes())

    def test_unproven_child_and_stale_next_claim_preserve_current_authority(self):
        first = self.first()
        self.native_event(first, self.first_id)
        next_args = self.next_task("staff", first["handoff"]["sha256"], 1)
        denied = self.call("--bind-task-id", "api", "--agent-id", self.second_id, *next_args, code=2)
        self.assertIn("no matching native", denied["error"])
        self.assertNotIn("agent_ref", self.tasks()["api"])
        bind = ("--bind-task-id", "api", "--agent-id", self.first_id)
        stale = self.call(*bind, *self.next_task("staff", "0" * 64, 1), code=2)
        self.assertEqual(self.first_id, stale["bound"]["agent_ref"]["agent_id"])
        self.assertIn("fingerprint changed", stale["error"])
        self.assertEqual("DECLARED", self.tasks()["staff"]["state"])
        busy = self.call(*self.next_task("staff", stale["bound"]["sha256"], 0), code=2)
        self.assertIn("not an admitted", busy["error"])
        self.assertEqual(stale["bound"], self.call(*bind)["bound"])
        next_result = self.call(*self.next_task("staff", stale["bound"]["sha256"], 1))
        self.assertEqual("staff", next_result["claim"]["target"]["task_id"])

    def test_bound_writer_completion_uses_exact_native_interval_after_historical_gap(self):
        first = self.first()
        self.native_event(first, self.first_id)
        bound = self.call("--bind-task-id", "api", "--agent-id", self.first_id)["bound"]
        task = self.tasks()["api"]
        prompt = first["handoff"]["prompt"]
        slot = Path(prompt.splitlines()[2].removeprefix("Path: ")).parent
        verification = slot / "current-verification.json"
        result_step = 13
        arguments = ("--task-id", "api", "--agent-id", self.first_id, "--expect-sha256", bound["sha256"],
                     "--verification-exit-code", "0", "--source", f"native-inbox:{self.first_id}/{result_step}",
                     "--evidence", "@" + str(verification))
        child_log = self.app / self.first_id / antigravity_dispatch._FULL_LOG
        child_log.parent.mkdir(parents=True)
        startup = system(0, f"[Message] timestamp=2026-12-02T10:08:16+08:00 sender={self.parent} "
                         f"priority=MESSAGE_PRIORITY_HIGH content={prompt}")
        parent_log = self.app / self.parent / antigravity_dispatch._FULL_LOG
        creation = [json.loads(line) for line in parent_log.read_bytes().splitlines()]
        historical = [step(number, "MODEL", "GENERIC", "Earlier run") for number in (1, 5, 4)]
        between = step(12, "MODEL", "GENERIC", "Intermediate current step")

        def send(sender=self.first_id, scope="request_id: request-1\ntask_id: api"):
            return system(result_step, f"[Message] timestamp=2026-12-02T10:08:17+08:00 sender={sender} "
                          f"priority=MESSAGE_PRIORITY_HIGH content=## Build-verify\n{scope}")

        def trace(*rows):
            parent_log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

        def start(row):
            child_log.write_text(json.dumps(row) + "\n", encoding="utf-8")

        commands = task.get("verification_commands", [])
        log = slot / "build.log"
        log.write_text("build verified\n", encoding="utf-8")
        result = {"schema_version": 1, "task_id": task["id"], "request_id": task["request_id"],
                  "agent_ref": task["agent_ref"], "claim_basis_sha256": task["claim_basis_sha256"],
                  "task_revision": None, "summary": "build verified", "verification": [
                      {"command": cmd, "exit_code": 0, "evidence": {"path": str(log), "sha256": records.digest(log.read_bytes())}}
                      for cmd in commands]}
        verification.write_text(json.dumps(result), encoding="utf-8")
        start(startup)
        wrong_role = deepcopy(creation[0])
        wrong_role["tool_calls"][0]["args"]["TypeName"] = "xy-qa"
        for label, rows, error in (
            ("gap inside", (*creation, send()), "creation-to-result interval"),
            ("mismatched creation role", (wrong_role, creation[1], between, send()), "creation-to-result interval"),
            ("spoofed child", (*creation, between, send(self.second_id)), "from this bound child"),
            ("outdated revision", (*creation, between, send(scope="task_revision: 1")), "from this bound child"),
            ("other scope", (*creation, between, send(scope="task_id: another")), "from this bound child"),
        ):
            with self.subTest(label=label):
                trace(*historical, *rows)
                self.assertIn(error, self.call(*arguments, command="complete-writer", code=2)["error"])
                self.assertEqual("RUNNING", self.tasks()["api"]["state"])

        trace(*historical, *creation, between, send(scope=f"request_id: {task['request_id']}\ntask_id: api"))
        start({**startup, "content": startup["content"].replace(first["claim"]["dispatch_marker"], "other claim")})
        self.assertIn("creation-to-result interval", self.call(*arguments, command="complete-writer", code=2)["error"])
        start(startup)
        bad = {**result, "claim_basis_sha256": "0" * 64}
        verification.write_text(json.dumps(bad), encoding="utf-8")
        self.assertIn("claim or revision", self.call(*arguments, command="complete-writer", code=2)["error"])
        bad = deepcopy(result)
        bad["verification"][0]["evidence"]["sha256"] = "0" * 64
        verification.write_text(json.dumps(bad), encoding="utf-8")
        self.assertIn("evidence fingerprint changed", self.call(*arguments, command="complete-writer", code=2)["error"])
        verification.write_text(json.dumps(result), encoding="utf-8")
        accepted = self.call(*arguments, command="complete-writer")
        self.assertEqual(("BUILD_VERIFIED", False), (accepted["state"], accepted["active"]))

    def test_shared_writer_handoff_uses_current_actual_inbox_fixture(self):
        from lib.delivery.worktree_cli import git, head, scope
        from lib.harness.qa import verification_evidence
        from lib.harness.task_graph.cli import export_current_task_pack
        from tests.harness.dispatch.test_writer_qa_handoff import writer_graph
        from tests.harness.qa.acceptance_fixtures import self_check

        source, _ = writer_graph(self.root)
        source["tasks"][0]["verification_commands"][1]["run"] = (
            "test -s src/one && printf 'fixture expected exit 3\\n' && exit 3")
        self.record.write_text(json.dumps(source))
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "commit", "--allow-empty", "-m", "baseline")
        base = head(self.root)
        changed = self.root / "src/one"
        changed.write_text("fixture delivery\n")
        git(self.root, "add", "--", "src/one")
        git(self.root, "commit", "-m", "delivery")
        launched = self.first()
        self.native_event(launched, self.first_id)
        bound = self.call("--bind-task-id", "api", "--agent-id", self.first_id)["bound"]
        task = self.tasks()["api"]
        prompt = launched["handoff"]["prompt"]
        slot = Path(prompt.splitlines()[2].removeprefix("Path: ")).parent

        def put(name, value):
            path = slot / name
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            path.write_bytes(body)
            return {"path": str(path), "sha256": records.digest(body)}

        pack = export_current_task_pack(records.decode(records.read_record(self.record)), "api",
                                        root=self.root, record_path=self.record)
        # Inbox 是隔离的宿主样本，交付证据则须从本次绑定和实际执行生成，含预期非零退出。
        pack_ref = put("writer.json", pack)
        checks = []
        for plan in task["verification_commands"]:
            run = verification_evidence.run(self.root, self.pm, self.record, self.first_id, pack_ref, plan["run"], 10)
            self.assertEqual(("passed", None), (run["status"], run["review"]), run)
            checks.append({**run["check"], "run_evidence": run["evidence"]})
        self.assertEqual([0, 3], [check["exit_code"] for check in checks])
        self.assertEqual({"src/one": records.digest(changed.read_bytes())}, checks[1]["inputs"])
        receipt = {"schema_version": 1, "project": str(self.root), "pm_id": self.pm, **bound["target"],
                   "agent_ref": task["agent_ref"], "claim_basis_sha256": task["claim_basis_sha256"],
                   "task_revision": None, "task_pack": pack_ref,
                   "files": {"src/one": [records.digest(changed.read_bytes()), 0]}, "checks": checks}
        receipt["self_review"] = self_check(pack, receipt)
        standards = [{k: v for k, v in leaf.items() if k != "domain"} for leaf in source["standards_contract"]["leaves"]]
        refs = {"verification": put("verification.json", receipt), "standards": put("standards.json", standards),
                "scope": put("scope.json", {"repositories": [scope(self.root, base, head(self.root))]})}
        arguments = ["--task-id", "api", "--expect-sha256", bound["sha256"], "--agy-inbox",
                     f"native-inbox:{self.first_id}/13"]
        for field, reference in refs.items():
            arguments.extend(("--" + field, reference["path"], "--" + field + "-sha256", reference["sha256"]))
        child_log = self.app / self.first_id / antigravity_dispatch._FULL_LOG
        child_log.parent.mkdir(parents=True)
        start = system(0, f"[Message] timestamp=2026-12-02T10:08:16+08:00 sender={self.parent} "
                          f"priority=MESSAGE_PRIORITY_HIGH content={prompt}")
        child_log.write_text(json.dumps(start) + "\n")
        parent_log = self.app / self.parent / antigravity_dispatch._FULL_LOG
        creation = [json.loads(line) for line in parent_log.read_bytes().splitlines()]
        old_gap = [step(number, "MODEL", "GENERIC", "old") for number in (1, 5, 4)]
        bridge = step(12, "MODEL", "GENERIC", "current")

        def delivered(sender, digest=refs["verification"]["sha256"]):
            return system(13, f"[Message] timestamp=2026-12-02T10:08:17+08:00 sender={sender} "
                          "priority=MESSAGE_PRIORITY_HIGH content=## Build-verify\n"
                          f"Writer verification SHA-256: {digest}\n"
                          "request_id: request-1\ntask_id: api")

        for terminal, reason in (
            ((delivered(self.first_id),), "creation-to-result interval"),
            ((bridge, delivered(self.second_id)), "native result from this bound child"),
            ((bridge, delivered(self.first_id, "0" * 64)), "does not identify this Writer verification receipt"),
        ):
            parent_log.write_text("".join(json.dumps(row) + "\n" for row in [*old_gap, *creation, *terminal]))
            result = self.call(*arguments, command="writer-to-qa")
            self.assertEqual(("RUNNING", True), (result["writer"]["state"], result["writer"]["active"]), result)
            self.assertIn(reason, result["writer"]["reason"], result)
            self.assertEqual(bound["sha256"], records.digest(self.record.read_bytes()))
        parent_log.write_text("".join(json.dumps(row) + "\n" for row in [*old_gap, *creation, bridge, delivered(self.first_id)]))
        result = self.call(*arguments, command="writer-to-qa")
        self.assertEqual(("BUILD_VERIFIED", "ready"), (result["writer"]["state"], result["qa"]["status"]), result)

    def test_interrupted_handoff_preserves_the_original_recoverable_claim(self):
        with patch.object(antigravity_pool, "handoff", side_effect=PermissionError("denied")):
            result = self.call("--register", *self.next_task("api", records.digest(self.record.read_bytes()), 2), code=2)
        receipt = self.call("--task-id", "api", command="claim-receipt")
        self.assertEqual(result, {"claim": receipt, "error": "denied"})
        replay = antigravity_pool.handoff(self.root, self.pm, receipt)
        self.assertEqual(receipt["dispatch_marker"], replay["prompt"].splitlines()[0])
        self.assertNotIn("agent_ref", self.tasks()["api"])

    def test_binding_uses_registered_name_for_a_physical_case_alias_only(self):
        first = self.first()
        self.native_event(first, self.first_id)
        alias = self.record.with_name(self.record.name.upper())
        same_file = alias.exists() and alias.samefile(self.record)
        # 大小写敏感的卷允许这两个拼写指向独立文件；相同字节也不能借用领取。
        other = self.record.with_name("unregistered.json") if same_file else alias
        original_bytes = records.read_record(self.record)
        other.write_bytes(original_bytes)
        self.assertFalse(other.samefile(self.record))
        slot = self.scope.index("--record") + 1
        self.scope[slot] = str(other)
        bind = ("--bind-task-id", "api", "--agent-id", self.first_id)
        self.assertIn("not registered", self.call(*bind, code=2)["error"])
        self.assertEqual(original_bytes, records.read_record(self.record))
        self.scope[slot] = str(alias if same_file else self.record)
        self.assertEqual(first["claim"], self.call("--task-id", "api", command="claim-receipt"))
        bound = self.call(*bind)["bound"]
        self.assertEqual(first["claim"]["target"], bound["target"])
        self.assertEqual(self.first_id, self.tasks()["api"]["agent_ref"]["agent_id"])
        self.assertEqual(original_bytes, other.read_bytes())

    def test_other_hosts_refuse_before_registration(self):
        with patch.object(task_pool_cli, "packaged_host", return_value="codex"):
            denied = self.call("--register", *self.next_task("api", records.digest(self.record.read_bytes()), 2), code=2)
        self.assertIn("Antigravity plugin package", denied["error"])
        self.assertEqual("DECLARED", self.tasks()["api"]["state"])
