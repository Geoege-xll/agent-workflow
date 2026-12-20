"""相同 PM 连续验收同一文件。原生子代理事件为夹具，验收与 Stop 判定走实际 Harness。"""

from contextlib import ExitStack, nullcontext
from copy import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import writer_native_receipts
from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import qa_settlement, task_delivery, task_pool
from lib.harness.task_graph import records
from tests.harness.dispatch import test_writer_qa_handoff as writers


class ReceiptChain:
    def __init__(self, work, host, owner, reviewer=None):
        self.reviewer = reviewer
        self.host = host
        self.owner = owner
        self.pm = f"{host}:{owner}"
        self.root = work / "project"
        self.file = self.root / "src/one"
        self.file.parent.mkdir(parents=True)
        self.native = work / "fixture-events"
        (self.native / "2026/12/05").mkdir(parents=True)
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "History fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        self.file.write_text("initial\n")
        git(self.root, "add", "--", "src/one")
        git(self.root, "commit", "-m", "synthetic baseline")
        self.originals = {}

    def bind(self, f, target):
        kind = target["task_id"]
        f.agent = ("fixture-" if self.host == "claude" else "/root/") + kind + "-" + f.request
        f.child = str(uuid4())
        f.claim = task_pool.operate(f.root, f.pm, "claim", writers.CAPACITY, target=target, expected=f.sha)
        if self.host == "claude":
            task_pool.arm_claude_observation(f.root, f.pm, target, f.sha)
        task_pool.bind(f.root, f.pm, f.claim, {"host": self.host, "agent_id": f.agent})
        return f.read_delivery(target, f.agent)

    def completion(self, f, proof, *, review=False):
        if self.host == "codex":
            path = f.rollout(verification=proof)
            if review:
                path.write_text(path.read_text().replace("## Build-verify\\nWriter verification SHA-256:",
                                                        "[Audit result] PASS\\nQA handoff SHA-256:"))
            return {"codex_rollout": path}
        header = "[Audit result] PASS\nQA handoff" if review else "## Build-verify\nWriter verification"
        task_pool.observe_claude({
            "cwd": str(self.root), "session_id": self.owner, "hook_event_name": "PostToolUse",
            "tool_name": "Agent", "tool_use_id": f.child, "tool_response": {"agentId": f.agent,
            "status": "completed", "content": [{"type": "text", "text": header + " SHA-256: " + proof["sha256"]}]}},
            project_dir=str(self.root))
        return {}

    def accept(self, request, *, rework=False):
        f = writers.WriterQAHandoffTest()
        f.root = f.execution = self.root
        f.native = self.native / "2026/12/05"
        f.host, f.owner, f.pm, f.request = self.host, self.owner, self.pm, request
        f.scratch = Path(records.scratch_workspace(f.root, request)["scratch_dir"])
        f.original = self.root / (request + ".json")
        f.target = {"record": str(f.original), "request_id": request, "task_id": "api"}
        graph, _ = writers.writer_graph(self.root)
        graph["request_id"] = request
        for task in graph["tasks"]:
            task.update(request_id=request, agent_alias=request + "-" + task["id"])
        command = "cat src/one"
        graph["tasks"][0]["verification_commands"] = [{"run": command, "inputs": ["src/one"], "expected": "exit 0"}]
        f.write(f.original, graph)
        task_pool.register(f.root, f.pm, str(f.original), f.sha, None)
        f.standards = f.write("standards.json", [{k: v for k, v in leaf.items() if k != "domain"}
                                                for leaf in graph["standards_contract"]["leaves"]])
        # 先正式签收，再变更同一文件。若只预制 QA_PASSED 状态，就不能证明前后两次内容相接。
        delivery = self.bind(f, f.target)
        base = head(f.root)
        self.file.write_text(("incomplete" if rework else request) + "\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", request)
        f.scope = f.write("scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        run = f.run_delivery(command, "src/one", delivery=delivery)["checks"][0]["run_evidence"]
        with patch.object(writer_native_receipts, "_codex_sessions", return_value=self.native):
            result = f.advance(**self.completion(f, f.verification))
        f.assertEqual("ready", result.get("qa", {}).get("status"), result)
        qa = {**f.target, "task_id": "qa"}
        if self.reviewer:
            review, terminal = self.reviewer(f, qa, run, self.compose)
        else:
            writer = copy(f)
            token, receipt = self.bind(f, qa)
            if rework:
                token, receipt, run = self.rework(writer, delivery[0], f, qa, token, receipt, run, base, command)
            review = self.compose(f, run, token, receipt)
            terminal = self.completion(f, review, review=True)
        sessions = (nullcontext() if self.reviewer else
                    patch.object(writer_native_receipts, "_codex_sessions", return_value=self.native))
        with sessions:
            settled = qa_settlement.settle(f.root, f.pm, qa, f.sha, handoff=review, **terminal)
        f.assertEqual("QA_PASSED", settled.get("state"), settled)
        self.originals[f.original] = f.sha
        for ref in f.load()["tasks"][-1]["request_receipt"].values():
            if isinstance(ref, dict) and "path" in ref:
                self.originals[Path(ref["path"])] = ref["sha256"]

    def rework(self, writer, writer_token, f, qa, token, receipt, run, base, command):
        # 旧稿必须先由同一审查者正式退回。保留失败签回及两次构建原件，禁止用最后一次 PASS 覆写。
        failed = self.compose(f, run, token, receipt, fail=True)
        path = f.rollout(verification=failed, segment=str(uuid4()))
        path.write_text(path.read_text().replace("## Build-verify\\nWriter verification SHA-256:",
                                                "[Audit result] FAIL\\nQA handoff SHA-256:"))
        with patch.object(writer_native_receipts, "_codex_sessions", return_value=self.native):
            result = qa_settlement.settle(f.root, f.pm, qa, f.sha, handoff=failed, codex_rollout=path)
            f.assertEqual("FAILED", result.get("state"), result)
            f.assertTrue(task_pool.qa_reminder(f.root, f.pm, codex_stop={"stop_hook_active": False}))
        self.originals[Path(failed["path"])] = failed["sha256"]
        action, = result["rework"]
        f.update({"tasks": {"api": {"rework_from_qa": action["rework_from_qa"]}}})
        f.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})

        def refresh(actor, kind, credential):
            args = (actor.root, actor.pm, actor.agent, actor.request, kind)
            issued = task_delivery.refresh(*args, credential, installed=None)
            key = issued["delivery_credential"]
            return key, task_delivery.read_task(*args, key, installed=None)

        delivery = refresh(writer, "api", writer_token)
        task_delivery.acknowledge(f.root, f.pm, writer.agent, f.request, "api", delivery[0], 1,
                                  "native:fixture-ack", installed=None)
        self.file.write_text(f.request + "\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "corrected delivery")
        writer.scope = writer.write("corrected-scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        writer.scratch = writer.scratch / "revision"
        writer.scratch.mkdir()
        checked = writer.run_delivery(command, "src/one", delivery=delivery)["checks"][0]["run_evidence"]
        with patch.object(writer_native_receipts, "_codex_sessions", return_value=self.native):
            ready = writer.advance(codex_rollout=writer.rollout(segment=str(uuid4())))
            f.assertEqual("BUILD_VERIFIED", ready["writer"]["state"], ready)
            f.assertIn("existing freeze", ready["qa"]["reason"])
        corrected = records.decode(records.read_record(Path(writer.scope["path"])))
        f.update({"tasks": {"qa": {"freeze_qa_scope": corrected}}})
        f.update({"tasks": {"qa": {"set": {"state": "RUNNING"}}}})
        new_token, updated = refresh(f, "qa", token)
        f.assertNotEqual(receipt["pack_sha256"], updated["pack_sha256"])
        return new_token, updated, checked

    def compose(self, f, run, token, receipt, *, fail=False):
        reading = f.delivery_cli("qa", token, "read-standards")
        rules = [rule for leaf in receipt["task_pack"]["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        decision = {
            "audit_result": "PASS", "verification_runs": [run],
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": {"project_read": {"sha256": reading["sha256"], "excluded": []},
                               "findings": [], "verification": [],
                               "acceptance": [{"state": "fixture scenario", "observed": self.file.read_text().strip()}]},
            "path_groups": [{"paths": ["src/one"], "rule_ids": rules, "reason": "reviewed delivery"}],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": ["diff:src/one"]}]}
        if fail:
            decision.update(audit_result="FAIL", review_details={"verification": [], "findings": [{
                "severity": "P1", "blocking": True, "owner_role": "xy-backend",
                "detail": "Unexpected incomplete value", "next_step": "Restore expected file contents",
                "evidence_refs": ["file:src/one:1"]}]})
        prefix = "failed-" if fail else ""
        decisions = f.write(prefix + "decisions.json", decision)
        review = f.write(prefix + "review.json", f.delivery_cli("qa", token, "compose", "--input", decisions["path"]))
        return review

    def prepare(self, state, *, rework=False):
        self.state = state
        # 夹具只写合成目录，独立宿主审查者由可选的 reviewer 入口提供。
        with (patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}),
              writers.working_root(self.root)):
            os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
            self.accept("previous")
            self.accept("successor", rework=rework)

    def verify_originals(self):
        # 宿主 Stop 可回收临时交接文件，回执中的逻辑定位仍须解析到同一份持久原件。
        with patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(self.state)}):
            for path, digest in self.originals.items():
                if records.digest(records.read_record(path, root=self.root)) != digest:
                    raise AssertionError(f"historical original changed: {path.name}")


class HistoryStopTest(unittest.TestCase):
    def test_same_pm_followup_then_unreviewed_edit(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")) as temp:
                work = Path(temp).resolve()
                state = work / "state"
                state.mkdir(mode=0o700)
                chain = ReceiptChain(work, host, str(uuid4()))
                chain.prepare(state, rework=host == "codex")
                event = {"stop_hook_active": False} if host == "codex" else None
                with (patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}),
                      patch.object(writer_native_receipts, "_codex_sessions", return_value=chain.native),
                      writers.working_root(chain.root)):
                    os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
                    for _ in range(2):
                        self.assertEqual("", task_pool.qa_reminder(chain.root, chain.pm, codex_stop=event))
                        view = task_pool.resume_view(chain.root, chain.pm)
                        items = {row["request_id"]: row for row in view["qa_checkpoints"]}
                        self.assertEqual({"previous": "qa_passed", "successor": "qa_passed"},
                                         {name: row["phase"] for name, row in items.items()})
                        self.assertEqual("successor_snapshot", items["previous"].get("acceptance_basis"))
                    def stop(*, fail=False, owner=chain.pm):
                        with ExitStack() as output:
                            message = task_pool.qa_reminder(chain.root, owner, codex_stop=event, output=output)
                            if fail:
                                raise BrokenPipeError("fixture output interrupted")
                            return message

                    chain.file.write_text("unreviewed\n")
                    with self.assertRaises(BrokenPipeError):
                        stop(fail=True)
                    self.assertFalse(stop(owner=host + ":" + str(uuid4())))
                    self.assertTrue(stop())
                    self.assertFalse(stop())
                    chain.file.write_text("unreviewed again\n")
                    # 保留两份真实注册，模拟只在其中一份请求核对时无法读取。另一份
                    # 已明确失效的验收也不能让部分视图重复续行或提前提交提示。
                    snapshot = task_pool._resume_report_snapshot

                    def partial(root, pm_id, request_id, **kwargs):
                        if request_id == "previous":
                            raise OSError("fixture: one index unavailable")
                        return snapshot(root, pm_id, request_id, **kwargs)

                    cache, = state.rglob("qa-stop.json")
                    prior = cache.read_bytes()
                    with patch.object(task_pool, "_resume_report_snapshot", partial):
                        mixed = task_pool.resume_view(chain.root, chain.pm)
                        self.assertIn("unreadable_pool_index", {r["reason"] for r in mixed["blockers"]})
                        self.assertIn("qa_receipt_invalid", {r["phase"] for r in mixed["qa_checkpoints"]})
                        for _ in range(2):
                            with self.assertRaisesRegex(OSError, "QA scope"):
                                stop()
                            self.assertEqual(prior, cache.read_bytes())
                    self.assertTrue(stop())
                    self.assertFalse(stop())
                    chain.file.write_text("successor\n")
                    self.assertFalse(stop())
                    chain.file.write_text("unreviewed again\n")
                    self.assertTrue(stop())
                    self.assertFalse(stop())
                    view = task_pool.resume_view(chain.root, chain.pm)
                    self.assertEqual({"previous": "qa_receipt_invalid", "successor": "qa_receipt_invalid"},
                                     {r["request_id"]: r["phase"] for r in view["qa_checkpoints"]})
                    chain.verify_originals()
