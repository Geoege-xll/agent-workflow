"""Run both task pool displays from the actual three packaged helper entry points."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from lib.harness.dispatch import task_pool
from tests.harness.dispatch.test_dispatch_admission import plugin_helper
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.harness.task_graph.test_task_graph_init import ADAPTER
from tests.harness.task_graph.test_task_graph_records import graph


POOL = "lib/task_pool_cli.py"
GRAPH = "lib/task_graph_cli.py"
CAPACITY = ("--configured-subagents", "1", "--configured-writers", "1", "--host-available-subagents", "1")


class CompactPoolViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="awf-compact-view-")
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name).resolve()
        cls.packages = {}
        for host in builder.HOSTS:
            archive = builder.build(PACK, cls.base / "archives", host)
            installed = cls.base / host
            installed.mkdir()
            builder.unpack_archive(archive, installed)
            cls.packages[host] = installed

    def setUp(self):
        # 同一验证进程内的源码登记与子进程中的候选插件各自解析实际来源。
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        temporary = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.project = self.workspace / "project"
        self.project.mkdir()
        (self.project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        legacy = self.workspace / "pool"
        legacy.mkdir(mode=0o700)
        self.env = dict(isolated_environment(self.workspace), TMPDIR=str(self.workspace),
                        AWF_TASK_POOL_STATE_HOME=str(legacy))
        self.uuids = {host: uuid4() for host in self.packages}

    def pool_root(self, host):
        if host == "antigravity":
            return Path(self.env[task_pool.STATE_HOME_ENV])
        key = {"codex": "PLUGIN_DATA", "claude": "CLAUDE_PLUGIN_DATA"}[host]
        return Path(self.env[key]) / "task-pools"

    def invoke(self, host, entry, *args, code=0):
        returncode = subprocess.run(
            [*plugin_helper(self.packages[host], self.project, entry), *map(str, args)],
            cwd=self.workspace, env=self.env, capture_output=True, timeout=45,
        )
        self.assertEqual(code, returncode.returncode, returncode.stdout + returncode.stderr)
        return returncode.stdout if code == 0 else returncode.stderr

    def pool(self, host, action, *args, pm_id=None, code=0):
        return self.invoke(host, POOL, action, "--root", self.project, "--pm-id",
                           pm_id or f"{host}:{self.uuids[host]}", *args, code=code)

    def scratch(self, host, request):
        return Path(json.loads(self.invoke(host, GRAPH, "scratch", "--root", self.project,
                                          "--request-id", request))["scratch_dir"])

    def compact(self, host, request, path, *args, pm_id=None, action="view"):
        return json.loads(self.pool(host, action, "--display", "concise", "--request-id", request,
                                    "--receipt", path, *args, pm_id=pm_id))

    def _write_original(self, path, request):
        value = graph()
        value.update(request_id=request, active_paths=[], active_semantic_locks=[])
        for task in value["tasks"]:
            task["request_id"] = request
        body = json.dumps(value, ensure_ascii=False).encode()
        path.write_bytes(body)
        return body

    def _write_register(self, host, path, request, *, pm_id=None):
        body = self._write_original(path, request)
        self.pool(host, "register", "--record", path, "--expect-sha256", hashlib.sha256(body).hexdigest(),
                  pm_id=pm_id)

    def _assert_receipt(self, result, path, raw):
        self.assertEqual(raw, path.read_bytes())
        self.assertEqual({"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "exit_code": 0},
                         result["receipt"])

    def _check_claim_preparation(self, host):
        request = f"{host}-prepare"
        original = self.project / "original.json"
        body = self._write_original(original, request)
        sha = hashlib.sha256(body).hexdigest()
        target = ("--record", original, "--request-id", request, "--task-id", "api")
        version = (*target, "--expect-sha256", sha)
        event = ("host-event", "creation", "--root", self.project, "--pm-id", f"{host}:{self.uuids[host]}",
                 *target, "--claim-sha256", sha)
        pending = json.loads(self.pool(host, "claim", *version, *CAPACITY, "--register", "--prepare-only"))
        self.assertEqual(body, original.read_bytes())
        self.assertFalse({"dispatch_marker", "startup_acknowledgment", "native_arguments"} & pending.keys())
        blocked = json.loads(self.invoke(host, POOL, *event))
        self.assertEqual("blocked", blocked["status"])
        self.assertNotIn("dispatch_marker", blocked)
        self.assertFalse(list(self.pool_root(host).rglob("codex-worker-*.json")))
        preparation = ("--preparation-id", pending["preparation_id"])
        issued = json.loads(self.pool(host, "claim", *version, *CAPACITY, *preparation))
        observed = json.loads(self.invoke(host, POOL, *event))
        self.assertEqual(("waiting", "native_creation_unknown", True),
                         (observed["status"], observed["reason"], observed["active"]))
        self.assertTrue(observed["dispatch_marker"].startswith("xyh_"))
        self.pool(host, "cancel-preparation", *target, "--expect-sha256", issued["claimed_sha256"],
                  *preparation, code=2)
        receipt = self.workspace / "issued.json"
        receipt.write_text(json.dumps(issued))
        self.pool(host, "release", "--receipt", receipt, "--outcome", "definitely_not_created", *CAPACITY, code=2)
        self.assertEqual(issued, json.loads(self.pool(host, "claim-receipt", *target)))
        row, = json.loads(self.pool(host, "resume-view", "--request-id", request))["in_flight"]
        self.assertEqual(("issued", "creation", True), (row["phase"], row["host_event"], row["active"]))
        self.assertNotIn("preparation_id", row)

    def test_codex_creation_parameters_require_issued_claim(self):
        self._check_claim_preparation("codex")

    def test_claude_creation_parameters_require_issued_claim(self):
        self._check_claim_preparation("claude")

    def codex_stop(self, **overrides):
        plugin = self.packages["codex"]
        command = json.loads((plugin / "hooks/hooks.json").read_bytes())["hooks"]["Stop"][0]["hooks"][0]["command"]
        event = {"hook_event_name": "Stop", "session_id": str(self.uuids["codex"]), "cwd": str(self.project),
                 "turn_id": "checkpoint-turn", "stop_hook_active": False, **overrides}
        observed = subprocess.run(["bash", "-c", command], cwd=self.project,
                                  env={**self.env, "PLUGIN_ROOT": str(plugin)}, input=json.dumps(event),
                                  capture_output=True, text=True, timeout=30, check=True)
        return json.loads(observed.stdout)

    def test_full_checkpoint_keeps_uncollected_writers_and_unbound_claim_separate(self):
        from copy import deepcopy
        from lib.harness.dispatch import task_delivery
        from tests.harness.dispatch.test_writer_qa_handoff import writer_graph
        from tests.harness.qa.test_foundation_qa import working_root

        host = "codex"
        owner = str(self.uuids[host])
        pm = f"{host}:{owner}"
        original = self.project / "current.json"
        source, _ = writer_graph(self.project, second=True)
        first, second, _, qa = source["tasks"]
        request = source["request_id"]
        third = deepcopy(second)
        third.update(id="third", agent_alias="root-backend-third", owned_paths=["src/three"])
        for document in third["controlled_document_access"]["documents"]:
            document["applies_to"] = third["owned_paths"]
        source["tasks"].insert(2, third)
        source["capacity"] = 3
        qa["depends_on"] = ["api", "second", "third"]
        for writer in (first, second, third):
            writer["blocks"] = ["qa"]
            # 不存在的共同父目录会保守锁定整棵子树。让准入看到三个独立的物理节点。
            (self.project / writer["owned_paths"][0]).mkdir(parents=True)
        original.write_text(json.dumps(source))
        stop = self.codex_stop
        # 源码 API 需要预建的私有覆盖目录，与本用例的 Codex 实体包指向同一隔离池。
        self.pool_root(host).mkdir(mode=0o700, parents=True)

        def sha():
            return hashlib.sha256(original.read_bytes()).hexdigest()

        def view(*flags):
            return json.loads(self.pool(host, "resume-view", "--request-id", request, *flags))

        with mock.patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(self.pool_root(host))}), working_root(self.project):
            task_pool.register(self.project, pm, str(original), sha(), None)
            self.assertEqual({}, stop())
            # 图中还有一个属于另一请求的可派只读任务，应为它保留独立名额。
            capacity = {"configured_subagents": 4, "configured_writers": 3, "host_available_subagents": 4}
            credentials = []
            for task in (first, second, third):
                target = {"record": str(original), "request_id": request, "task_id": task["id"]}
                claimed = task_pool.operate(self.project, pm, "claim", capacity, target=target, expected=sha())
                if task is third:
                    break
                ref = {"host": host, "agent_id": "/root/" + task["id"]}
                task_pool.bind(self.project, pm, claimed, ref)
                grant = task_delivery.issue_bound(self.project, pm, {"status": "bound", "target": target,
                                                                    "agent_ref": ref}, installed=None)
                credentials.append(grant["delivery_credential"])
                if task is second:
                    before = view()
                    pending = {item["task_id"]: item for item in before["qa_checkpoints"][0]["writers"]}
                    self.assertEqual("task_read_pending", pending["second"]["phase"])
                task_delivery.read_task(self.project, pm, ref["agent_id"], request, task["id"],
                                        credentials[-1], installed=None)
        original_sha = sha()
        state = {file: file.read_bytes() for file in self.pool_root(host).rglob("*") if file.is_file()}
        current = view()
        checkpoint, = current["qa_checkpoints"]
        self.assertEqual(("qa", "DECLARED", "writers_pending"),
                         (checkpoint["task_id"], checkpoint["state"], checkpoint["phase"]))
        self.assertEqual(["api", "second", "third"], checkpoint["pending_writer_ids"])
        first, second, third = checkpoint["writers"]
        for writer in (first, second):
            self.assertEqual(("writer_verification_pending", "verify_original_writer_result"),
                             (writer["phase"], writer["next_action"]))
            self.assertIn("native_result", writer["missing"])
        self.assertEqual(("binding_pending", "read_claim_receipt"), (third["phase"], third["next_action"]))
        self.assertEqual([], current["accepted"])
        self.assertEqual("unchanged", view("--known-fingerprint", current["observation_sha256"])["status"])
        self.assertEqual([], json.loads(self.pool(host, "resume-view", "--request-id", "another-request"))["qa_checkpoints"])
        with mock.patch.dict(self.env, CODEX_THREAD_ID=str(uuid4())):
            self.assertEqual({}, stop(last_assistant_message="QA PASS"))
        self.assertEqual({}, stop(stop_hook_active=True, last_assistant_message="WAIT"))
        reminder = stop(last_assistant_message="QA PASS")
        self.assertEqual("block", reminder["decision"])
        self.assertIn("resume-view", reminder["reason"])
        self.assertIn("--request-id " + request, reminder["reason"])
        self.assertNotIn(str(self.project), reminder["reason"])
        self.assertNotIn(str(self.packages[host]), reminder["reason"])
        line = checkpoint["blocker_report"]
        self.assertEqual({}, stop(last_assistant_message="QA 未通过，仍需复查。"))
        self.assertEqual({}, stop(last_assistant_message="Quoted: " + line))
        self.assertFalse(view()["qa_checkpoints"][0]["blocker_reported"])
        self.assertEqual({}, stop(stop_hook_active=True))
        self.assertEqual({}, stop(session_id=str(uuid4()), last_assistant_message=line))
        self.assertEqual({}, stop(agent_id="/root/api", last_assistant_message=line))
        self.assertTrue(all(token not in json.dumps([current, reminder]) for token in credentials))
        self.assertEqual(original_sha, sha())
        self.assertEqual(state, {file: file.read_bytes() for file in state})
        emitted, = self.pool_root(host).rglob("qa-stop.json")
        self.assertNotIn(line, emitted.read_text())

        # 本轮首次提示后的 PM 完整答复仍会经过 nested Stop，下一轮从另一个进程恢复。
        self.assertEqual({}, stop(stop_hook_active=True, last_assistant_message=line))
        self.assertEqual({}, stop(turn_id="later-turn", last_assistant_message="unrelated"))
        seen = view("--known-fingerprint", current["observation_sha256"])
        self.assertTrue(seen["qa_checkpoints"][0]["blocker_reported"])
        self.assertEqual(current["in_flight"], seen["in_flight"])
        self.assertEqual([], seen["accepted"])
        self.assertEqual(original_sha, sha())
        extra, = [file for file in self.pool_root(host).rglob("*") if file.is_file() and file not in state and file != emitted]
        self.assertNotIn(line, extra.read_text())
        self.assertEqual(state, {file: file.read_bytes() for file in state})

        # 父阶段仍为 writers_pending，只有一名 Writer 的绑定改变。旧句不能覆盖新状态。
        with mock.patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(self.pool_root(host))}), working_root(self.project):
            task_pool.bind(self.project, pm, claimed, {"host": host, "agent_id": "/root/third"})
        changed = view()["qa_checkpoints"][0]
        self.assertEqual(checkpoint["phase"], changed["phase"])
        self.assertNotEqual(line, changed["blocker_report"])
        self.assertEqual("block", stop(last_assistant_message=line)["decision"])
        self.assertEqual({}, stop(last_assistant_message=changed["blocker_report_en"]))
        self.assertEqual({}, stop(turn_id="resumed"))

    def test_codex_stop_distinguishes_parallel_requests_in_one_original(self):
        from concurrent.futures import ThreadPoolExecutor
        from copy import deepcopy
        from tests.harness.dispatch.test_writer_qa_handoff import writer_graph

        source, _ = writer_graph(self.project)
        writer, qa = source["tasks"]
        writer.update(state="BUILD_VERIFIED", agent_ref={"host": "codex", "agent_id": "/root/first"})
        other, reviewer = deepcopy(writer), deepcopy(qa)
        other.update(id="other", request_id="request-2", agent_alias="other-writer", owned_paths=["src/other"],
                     semantic_locks=["other"], agent_ref={"host": "codex", "agent_id": "/root/second"})
        for document in other["controlled_document_access"]["documents"]:
            document["applies_to"] = other["owned_paths"]
        reviewer.update(id="review", request_id="request-2", agent_alias="other-reviewer")
        source["tasks"].extend([other, reviewer])
        original = self.project / "parallel.json"
        original.write_text(json.dumps(source))
        self.pool("codex", "register", "--record", original, "--expect-sha256",
                  hashlib.sha256(original.read_bytes()).hexdigest())

        def checkpoints():
            return json.loads(self.pool("codex", "resume-view"))["qa_checkpoints"]

        one, two = checkpoints()
        self.assertNotEqual(one["blocker_report"], two["blocker_report"])
        with ThreadPoolExecutor(max_workers=2) as workers:
            calls = [workers.submit(self.codex_stop, last_assistant_message=one["blocker_report"]) for _ in range(2)]
            replies = [call.result() for call in calls]
            self.assertIn({}, replies)
            notice, = [item for item in replies if item]
            self.assertEqual("block", notice.get("decision"), notice)
            self.assertIn("--request-id request-2", notice["reason"])
        self.assertEqual([True, False], [row["blocker_reported"] for row in checkpoints()])
        # 同一 PM 下已报告和仍待 QA 的两项并存。坏报告不能绕过去重循环 block，
        # 也不能清空另一项已发出的提示或改写损坏现场。
        cache, = self.pool_root("codex").rglob("qa-stop.json")
        report, = self.pool_root("codex").rglob("codex-qa-report-*.json")
        emitted = cache.read_bytes()
        for broken in (report, cache):
            saved = broken.read_bytes()
            for bad in (b"{", b'{"bad":1}'):
                broken.write_bytes(bad)
                for _ in range(2):
                    self.assertEqual({"systemMessage"}, set(self.codex_stop()))
                self.assertEqual(bad, broken.read_bytes())
                if broken == report:
                    self.assertEqual(emitted, cache.read_bytes())
                    result = json.loads(self.pool("codex", "resume-view"))
                    self.assertIn("reminder_state_unavailable", [row["reason"] for row in result["blockers"]])
                    self.assertFalse(result["accepted"])
            broken.write_bytes(saved)
            self.assertEqual({}, self.codex_stop())
        reviewer.update(state="BLOCKED")
        original.write_text(json.dumps(source))
        self.assertEqual({}, self.codex_stop())
        one, two = checkpoints()
        self.assertTrue(one["blocker_reported"])
        self.assertEqual("qa_unavailable", two["phase"])
        reviewer.update(state="DECLARED")
        original.write_text(json.dumps(source))
        saved = cache.read_bytes()
        cache.write_bytes(b"[")
        self.assertEqual({"systemMessage"}, set(self.codex_stop()))
        cache.write_bytes(saved)
        self.assertIn("--request-id request-2", self.codex_stop()["reason"])
        self.assertEqual({}, self.codex_stop())

    def test_peer_resume_requires_matching_native_host_and_physical_project(self):
        host = "codex"
        private = "private-token-XYZ"
        record = self.project / "secret-record.json"
        source = json.loads(self._write_original(record, private))
        topic = "docs/plans/payout.md"
        path = self.project / topic
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((PACK / "templates/docs/PLAN.md").read_text() + "\n" + private)
        source["tasks"][0]["controlled_document_projection"] = {
            "project_docs_update": "required", "affected_features": [topic], "change_type": "updated",
            "project_index_update": "not_required", "reason": private}
        record.write_text(json.dumps(source))
        before = record.read_bytes()
        self.pool(host, "register", "--record", record, "--expect-sha256", hashlib.sha256(before).hexdigest())
        original = f"codex:{self.uuids[host]}"
        observer = str(uuid4())
        pm = "codex:" + observer

        def read(*args):
            return json.loads(self.pool(host, "resume-view", *args, pm_id=pm))

        self.assertNotIn("other_pms", read())
        self.env["CODEX_THREAD_ID"] = observer
        self.env["CLAUDE_CODE_SESSION_ID"] = observer
        self.assertIn("PM identity", self.pool(host, "resume-view", pm_id=original, code=2).decode())
        view = read("--display", "concise")
        self.assertEqual(("current_pm", [], [], []),
                         (view["scope"], view["in_flight"], view["accepted"], view["qa_checkpoints"]))
        peers = view["other_pms"]
        self.assertEqual(("observed", True, False, "return_to_original_pm"),
                         (peers["status"], peers["read_only"], peers["truncated"], peers["next_action"]))
        row, = peers["requests"]
        self.assertEqual((hashlib.sha256(original.encode()).hexdigest()[:12], 1, 0, 1),
                         (row["pm"], row["tasks"], row["active"], row["documents_pending"]))
        self.assertEqual((True, [topic], 1, 1), (row["requirements_confirmed"], row["topics"],
                                                row["documents_assessed"], row["documents_required"]))
        for text in (original, private, str(record), "secret-record", "action_args", "delivery_command"):
            self.assertNotIn(text, json.dumps(peers))
        self.assertEqual("unchanged", read("--display", "concise", "--known-fingerprint",
                                           view["observation_sha256"])["status"])
        external = self.workspace / "outside.md"
        path.rename(external)
        path.symlink_to(external)
        self.assertEqual([], read()["other_pms"]["requests"][0]["topics"])
        path.unlink()
        path.write_text("Not a controlled plan")
        self.assertEqual([], read()["other_pms"]["requests"][0]["topics"])
        self.assertNotIn("other_pms", read("--request-id", private))
        self.assertEqual([], json.loads(self.pool("claude", "resume-view", pm_id="claude:" + observer))[
            "other_pms"]["requests"])
        neighbor = self.workspace / "neighbor"
        neighbor.mkdir()
        (neighbor / "project.yaml").write_text(ADAPTER)
        with mock.patch.object(self, "project", neighbor):
            self.assertEqual([], read()["other_pms"]["requests"])
        self.assertEqual(before, record.read_bytes())
        self.assertFalse(list(self.pool_root(host).rglob(hashlib.sha256(pm.encode()).hexdigest())))
        changed = json.loads(before)
        changed["tasks"][0]["goal"] = "unregistered external edit"
        record.write_text(json.dumps(changed))
        stale = read("--display", "concise", "--known-fingerprint", view["observation_sha256"])
        self.assertEqual(("partial", []), (stale["other_pms"]["status"], stale["other_pms"]["requests"]))

    def test_scoped_checkpoint_retains_a_transitive_writer_under_its_original_request(self):
        from tests.harness.dispatch.test_writer_qa_handoff import writer_graph

        source, _ = writer_graph(self.project, second=True)
        first, shared, _, qa = source["tasks"]
        shared.update(request_id="dependency", blocks=["api"])
        first.update(depends_on=["second"], blocks=["qa"])
        qa.update(depends_on=["api"])
        original = self.project / "shared.json"
        original.write_text(json.dumps(source))
        self.pool("codex", "register", "--record", original, "--expect-sha256", hashlib.sha256(original.read_bytes()).hexdigest())
        view = json.loads(self.pool("codex", "resume-view", "--request-id", source["request_id"]))
        checkpoint, = view["qa_checkpoints"]
        self.assertEqual({("api", source["request_id"]), ("second", "dependency")},
                         {(item["task_id"], item["request_id"]) for item in checkpoint["writers"]})
        self.assertEqual({"api", "qa"}, {item["task_id"] for item in view["in_flight"]})

    def test_packaged_observations_keep_legacy_bytes_and_show_changes(self):
        for host in self.packages:
            with self.subTest(host=host):
                existing_state = set(self.pool_root(host).rglob("*"))
                full = self.pool(host, "view", *CAPACITY)
                self.assertEqual(existing_state, set(self.pool_root(host).rglob("*")))
                self.assertEqual([], json.loads(full)["tasks"])
                request = f"{host}-observation"
                scratch = self.scratch(host, request)
                self.assertEqual([], list(scratch.iterdir()))
                unregistered_path = scratch / "unregistered.json"
                refused = self.pool(host, "view", "--display", "concise", "--request-id", request,
                                    "--receipt", unregistered_path, code=2)
                self.assertIn("registered", json.loads(refused)["error"])
                self.assertFalse(unregistered_path.exists())
                self.assertEqual(existing_state, set(self.pool_root(host).rglob("*")))
                self._write_register(host, self.project / f"{request}.json", request)
                registered_full = self.pool(host, "view", *CAPACITY)

                first_path = scratch / "first.json"
                unrelated = scratch / ".receipt-unknown"
                unrelated.write_bytes(b"owned by another operation")
                first = self.compact(host, request, first_path, *CAPACITY)
                self._assert_receipt(first, first_path, registered_full)
                self.assertEqual({unrelated, first_path}, set(scratch.iterdir()))
                self.pool(host, "view", "--display", "concise", "--request-id", request,
                          "--receipt", first_path, *CAPACITY, code=2)
                self.assertEqual({unrelated, first_path}, set(scratch.iterdir()))
                self.assertEqual(b"owned by another operation", unrelated.read_bytes())
                self.assertEqual("observed", first["status"])
                self.assertEqual({"host": host, "host_available_subagents": 1}, first["scope"])
                self.assertEqual(0, first["admission"]["remaining_subagent_slots"])

                next_path = scratch / "same.json"
                same = self.compact(host, request, next_path, *CAPACITY, "--known-fingerprint", first["fingerprint"],
                                    action="status")
                self._assert_receipt(same, next_path, registered_full)
                self.assertEqual({"status", "schema_version", "fingerprint", "receipt"}, set(same))
                self.assertEqual("unchanged", same["status"])
                self.assertEqual(first["fingerprint"], same["fingerprint"])

                independent_path = scratch / "independent.json"
                independent = self.compact(host, request, independent_path, *CAPACITY)
                self._assert_receipt(independent, independent_path, registered_full)
                self.assertEqual("observed", independent["status"])
                self.assertEqual(first["tasks"], independent["tasks"])

                changed_request = f"{host}-next"
                original = self.project / f"{changed_request}.json"
                self._write_register(host, original, changed_request)
                changed_path = scratch / "changed.json"
                changed = self.compact(host, request, changed_path, *CAPACITY, "--known-fingerprint", same["fingerprint"])
                changed_raw = self.pool(host, "view", *CAPACITY)
                self._assert_receipt(changed, changed_path, changed_raw)
                self.assertEqual("observed", changed["status"])
                task, = [row for row in changed["tasks"] if row["request_id"] == changed_request]
                self.assertEqual(str(original), task["record"])
                self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), task["sha256"])
                self.assertEqual("DECLARED", task["state"])
                self.assertNotIn("goal", task)
                self.assertEqual(1, changed["admission"]["candidate_count"])
                self.assertEqual(1, changed["admission"]["waiting_count"])
                self.assertNotIn("candidates", changed["admission"])
                self.assertNotIn("waiting", changed["admission"])
                self.assertEqual([{"record": str(original), "request_id": changed_request, "task_id": task["task_id"]}],
                                 json.loads(changed_raw)["admission"]["candidates"])

                no_slots = (*CAPACITY[:-1], "0")
                waiting_path = scratch / "waiting.json"
                waiting = self.compact(host, request, waiting_path, *no_slots,
                                       "--known-fingerprint", changed["fingerprint"])
                waiting_raw = self.pool(host, "view", *no_slots)
                self._assert_receipt(waiting, waiting_path, waiting_raw)
                self.assertEqual("observed", waiting["status"])
                self.assertEqual(0, waiting["admission"]["remaining_subagent_slots"])
                self.assertEqual(0, waiting["scope"]["host_available_subagents"])
                self.assertEqual(0, waiting["admission"]["candidate_count"])
                self.assertEqual(2, waiting["admission"]["waiting_count"])
                self.assertIn("thread_capacity", json.loads(waiting_raw)["admission"]["waiting"][0]["reasons"])

                registered_bytes = original.read_bytes()
                original.unlink()
                error_path = scratch / "error.json"
                first_error = self.compact(host, request, error_path, *CAPACITY)
                repeated_error_path = scratch / "error-repeat.json"
                repeated_error = self.compact(host, request, repeated_error_path, *CAPACITY,
                                              "--known-fingerprint", first_error["fingerprint"])
                self._assert_receipt(repeated_error, repeated_error_path, self.pool(host, "view", *CAPACITY))
                self.assertEqual("diagnostics", repeated_error["status"])
                self.assertTrue(repeated_error["errors"])
                self.assertEqual(first_error["errors"], repeated_error["errors"])
                self.assertIsNone(repeated_error["admission"])
                self.assertEqual(str(self.project), repeated_error["scope"]["project"])
                # The next host uses this project; end this host's missing-original scenario.
                original.write_bytes(registered_bytes)

    def test_valid_sha_only_suppresses_the_same_scope_and_observation(self):
        request = "scope"
        scratch = self.scratch("codex", request)
        original = self.project / "scope.json"
        self._write_register("codex", original, request)
        alternate = "same-pool-different-request"
        alternate_original = self.project / "alternate.json"
        alternate_scratch = self.scratch("codex", alternate)
        self._write_register("codex", alternate_original, alternate)
        known = self.compact("codex", request, scratch / "first.json", *CAPACITY)["fingerprint"]
        for label, args in (
            ("different-query", (*CAPACITY, "--query", "no matching tasks")),
            ("changed-host-observation", (*CAPACITY[:-1], "2")),
        ):
            with self.subTest(label=label):
                changed = self.compact("codex", request, scratch / f"{label}.json", *args,
                                       "--known-fingerprint", known)
                self.assertEqual("observed", changed["status"])
                self.assertNotEqual(known, changed["fingerprint"])
        changed_request_path = alternate_scratch / "different-request.json"
        changed_request = self.compact("codex", alternate, changed_request_path, *CAPACITY,
                                       "--known-fingerprint", known)
        self._assert_receipt(changed_request, changed_request_path, (scratch / "first.json").read_bytes())
        self.assertEqual("observed", changed_request["status"])
        self.assertNotEqual(known, changed_request["fingerprint"])

        self.project.rename(self.workspace / "previous-project")
        self.project.mkdir()
        (self.project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        # 同路径新项目不能接管旧账本。独立的数据目录才允许重新登记并比较观察指纹。
        body = self._write_original(original, request)
        refused = self.pool("codex", "register", "--record", original, "--expect-sha256",
                            hashlib.sha256(body).hexdigest(), code=2)
        self.assertIn("project identity or resource ledger changed", json.loads(refused)["error"])
        self.env["PLUGIN_DATA"] = str(self.workspace / "different-project-data")
        self._write_register("codex", original, request)
        self._write_register("codex", alternate_original, alternate)
        new_project_path = scratch / "different-project-node.json"
        new_project = self.compact("codex", request, new_project_path, *CAPACITY,
                                   "--known-fingerprint", known)
        self._assert_receipt(new_project, new_project_path, (scratch / "first.json").read_bytes())
        self.assertEqual("observed", new_project["status"])
        self.assertNotEqual(known, new_project["fingerprint"])

    def test_receipt_is_exclusive_and_cannot_cross_existing_request_boundary(self):
        request = "receipt-boundary"
        scratch = self.scratch("antigravity", request)
        outside = self.workspace / "outside.json"
        existing = scratch / "existing.json"
        existing.write_bytes(b"keep")
        link = scratch / "linked.json"
        link.symlink_to(outside)
        # Even after scratch cleanup, a missing filename registered as a durable original is reserved.
        registered = scratch / "original.json"
        self._write_register("antigravity", registered, request)
        original_body = registered.read_bytes()
        registered.unlink()
        receipt = scratch / "durable-observation.json"
        observed = self.compact("antigravity", request, receipt)
        raw = self.pool("antigravity", "view")
        self._assert_receipt(observed, receipt, raw)
        self.assertEqual({"host": "antigravity"}, observed["scope"])
        task, = observed["tasks"]
        self.assertEqual(str(registered), task["record"])
        self.assertEqual(hashlib.sha256(original_body).hexdigest(), task["sha256"])
        self.assertNotIn("storage_path", task)
        original_path = Path(json.loads(raw)["tasks"][0]["storage_path"])
        self.assertEqual(original_body, original_path.read_bytes())
        destinations = (
            str(outside), str(existing), str(link), str(registered), str(receipt),
            str(scratch.parent / f"request-{'c' * 64}" / "missing.json"),
            f"{scratch}/../{scratch.name}/alias.json",
        )
        for destination in destinations:
            with self.subTest(destination=destination):
                failure = self.pool("antigravity", "view", "--display", "concise", "--request-id", request,
                                    "--receipt", destination, code=2)
                self.assertIn("error", json.loads(failure))
        self.assertEqual(b"keep", existing.read_bytes())
        self.assertTrue(link.is_symlink())
        self.assertFalse(outside.exists())
        self.assertFalse(registered.exists())
        self.assertEqual([], list(scratch.glob(".receipt-*")))
        for args in (("--display", "concise", "--request-id", request),
                     ("--display", "concise", "--receipt", scratch / "new.json"),
                     ("--receipt", scratch / "new.json"),
                     ("--display", "concise", "--request-id", request, "--receipt", scratch / "new.json",
                      "--known-fingerprint", "bad")):
            self.assertIn("error", json.loads(self.pool("antigravity", "status", *args, code=2)))
        self.assertFalse((scratch / "new.json").exists())

    def test_existing_scratch_requires_its_exact_registered_pm_and_request(self):
        host = "codex"
        request_a, request_b = "request-a", "request-b"
        scratch_a = self.scratch(host, request_a)
        scratch_b = self.scratch(host, request_b)
        original_a = self.project / "a.json"
        other_pm = f"{host}:{uuid4()}"
        self._write_register(host, original_a, request_a)
        self._write_register(host, self.project / "b.json", request_b, pm_id=other_pm)

        target_a, target_b = scratch_a / "view.json", scratch_b / "view.json"
        for request, expected in ((request_a, "selected request scratch slot"), (request_b, "registered")):
            with self.subTest(request=request):
                failure = self.pool(host, "status", "--display", "concise", "--request-id", request,
                                    "--receipt", target_b, code=2)
                self.assertIn(expected, json.loads(failure)["error"])
                self.assertFalse(target_b.exists())

        correct_a = self.compact(host, request_a, target_a)
        correct_b = self.compact(host, request_b, target_b, pm_id=other_pm,
                                 action="status")
        self._assert_receipt(correct_a, target_a, self.pool(host, "view"))
        self._assert_receipt(correct_b, target_b, self.pool(host, "view", pm_id=other_pm))
        self.assertNotEqual(correct_a["fingerprint"], correct_b["fingerprint"])
        cross_host = scratch_a / "different-host.json"
        failure = self.pool("claude", "view", "--display", "concise", "--request-id", request_a,
                            "--receipt", cross_host, pm_id=f"codex:{self.uuids[host]}", code=2)
        self.assertIn("PM identity of the packaged host", json.loads(failure)["error"])
        self.assertFalse(cross_host.exists())

        # Reject a competing registration before it can make the original receipt ambiguous.
        denied = self.pool(host, "register", "--record", original_a, "--expect-sha256",
                           hashlib.sha256(original_a.read_bytes()).hexdigest(), pm_id=other_pm, code=2)
        self.assertIn("ownership overlaps", json.loads(denied)["error"])
        ambiguous = scratch_a / "ambiguous.json"
        failure = self.pool(host, "view", "--display", "concise", "--request-id", request_a,
                            "--receipt", ambiguous, pm_id=other_pm, code=2)
        self.assertIn("registered", json.loads(failure)["error"])
        self.assertFalse(ambiguous.exists())
        self._assert_receipt(self.compact(host, request_a, ambiguous), ambiguous, self.pool(host, "view"))

    def test_missing_durable_original_cannot_be_replaced_by_a_receipt(self):
        host = "codex"
        request = "missing-request"
        scratch = self.scratch(host, request)
        original = scratch / "original.json"
        body = self._write_original(original, request)
        registered = json.loads(self.pool(host, "register", "--record", original,
                                          "--expect-sha256", hashlib.sha256(body).hexdigest()))
        index, = self.pool_root(host).rglob("index.json")
        index_body = index.read_bytes()
        original.unlink()
        Path(registered["storage_path"]).unlink()
        raw = self.pool(host, "view", *CAPACITY)
        failure = self.pool(host, "view", "--display", "concise", "--request-id", request,
                            "--receipt", original, code=2)
        self.assertIn("registered", json.loads(failure)["error"])
        self.assertFalse(original.exists())
        receipt_path = scratch / "diagnostics.json"
        diagnostics = self.compact(host, request, receipt_path, *CAPACITY)
        self.assertEqual("diagnostics", diagnostics["status"])
        self.assertEqual(str(original), diagnostics["errors"][0]["record"])
        self._assert_receipt(diagnostics, receipt_path, raw)
        self.assertEqual(index_body, index.read_bytes())

    def test_replacement_build_at_same_plugin_path_and_version_refreshes_observation(self):
        host = "codex"
        request = "same-version-replacement"
        scratch = self.scratch(host, request)
        self._write_register(host, self.project / "original.json", request)
        before_path = scratch / "before.json"
        before = self.compact(host, request, before_path)

        plugin = self.packages[host]
        source = self.workspace / "replacement-source"
        ignored = shutil.ignore_patterns(".git", ".codegraph", "__pycache__", ".awf-task-pool-test-*")
        shutil.copytree(PACK, source, ignore=ignored)
        workflow = source / "product/WORKFLOW.md"
        workflow.write_bytes(workflow.read_bytes() + b"\n")
        replacement = builder.build(source, self.workspace / "replacement-archive", host)
        original = plugin.with_name("codex-before-replacement")
        old_manifest = (plugin / "sources.json").read_bytes()
        plugin.rename(original)

        def restore():
            shutil.rmtree(plugin, ignore_errors=True)
            original.rename(plugin)

        self.addCleanup(restore)
        plugin.mkdir()
        builder.unpack_archive(replacement, plugin)
        new_manifest = (plugin / "sources.json").read_bytes()
        self.assertNotEqual(old_manifest, new_manifest)
        self.assertEqual(json.loads(old_manifest)["plugin_version"], json.loads(new_manifest)["plugin_version"])
        after_path = scratch / "after.json"
        after = self.compact(host, request, after_path, "--known-fingerprint", before["fingerprint"])
        self._assert_receipt(after, after_path, before_path.read_bytes())
        self.assertEqual("observed", after["status"])
        self.assertNotEqual(before["fingerprint"], after["fingerprint"])
        self.assertEqual(before["tasks"], after["tasks"])

    def test_packaged_status_receipt_stays_in_registered_request_scratch(self):
        for host in self.packages:
            with self.subTest(host=host):
                request = f"{host}-receipt"
                receipt = self.scratch(host, request) / "view.json"
                self._write_register(host, self.project / f"{request}.json", request)
                outside = self.workspace / f"{host}-outside.json"
                error = self.pool(host, "status", "--display", "concise", "--request-id", request,
                                  "--receipt", outside, code=2)
                self.assertIn("scratch", json.loads(error)["error"])
                self.assertFalse(outside.exists())
                result = self.compact(host, request, receipt, "--known-fingerprint", "0" * 64, action="status")
                self.assertEqual("observed", result["status"])
                self.assertTrue(receipt.is_file())
