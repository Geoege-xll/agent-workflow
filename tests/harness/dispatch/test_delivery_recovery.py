"""Exercise the original PM's undelivered withdrawal through the real pool CLI and CAS."""

from collections import ChainMap
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.task_graph.test_scheduler_boundaries import no_document_change
from lib.delivery import qa_handoff_cli
from lib.harness.dispatch import delivery_recovery, host_events, pool_cli, task_delivery, task_pool
from lib.harness.task_graph import cli, records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.dispatch_contract import ManagedCreationDispatch
from plugins import source_pack
from tests.harness.dispatch import test_host_events as fixtures


class DeliveryRecoveryTest(unittest.TestCase):
    def setUp(self):
        # 首次签发和 QA CLI 复核须使用同一宿主前缀，不能在签发后临时切换。
        self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        helpers = fixtures.HostEventsTest()
        self.addCleanup(helpers.doCleanups)
        (self.f, self.claim, package, self.parent, parents, self.child,
         children, native_flags, flags, self.write) = helpers.invalid_startup_fixture(managed=True)
        self.parents = parents[:5]
        self.children = children[:3] + children[-2:]
        self.write(self.child, self.children)
        self.write(self.parent, self.parents)
        f = self.f
        self.enterContext(patch.dict(os.environ, {"CODEX_THREAD_ID": f.owner}))
        # 交接读受管夹具包，任务图仍在源码上下文读取当前工程规范。
        environ = ChainMap({"AGENT_WORKFLOW_PLUGIN_ROOT": str(package)}, os.environ)
        self.enterContext(patch.object(task_delivery, "os", SimpleNamespace(environ=environ)))
        self.enterContext(patch.object(task_delivery, "PACKAGE", package))
        self.enterContext(patch.object(host_events, "PACKAGE", package))
        self.enterContext(patch.object(source_pack, "ROOT", package))
        for module in (pool_cli, task_delivery):
            self.enterContext(patch.object(module, "packaged_host", return_value="codex"))
        self.enterContext(patch.object(pool_cli, "dispatch_policy", return_value=ManagedCreationDispatch("codex")))
        template = package / "native-agent-templates/codex/xy-backend.toml"
        self.enterContext(patch.object(host_events, "require_codex_dispatch_role",
                                       return_value={"definition_sha256": records.digest(template.read_bytes())}))
        self.scope = ["--root", str(f.root), "--pm-id", f.pm, "--record", str(f.original),
                      "--request-id", f.request, "--task-id", "api"]
        self.creation = ["host-event", "creation", *self.scope, *flags, *native_flags]
        bound = self.invoke(self.creation)
        self.assertIn("delivery_command", bound)
        self.assertNotIn("delivery_credential", bound)
        self.agent = bound["agent_ref"]["agent_id"]
        self.ref = bound["agent_ref"]
        self.startup = bound["native_creation_evidence"]["startup"]
        self.initial = f.sha
        with task_pool._index(f.root, f.pm, create=False) as (index, data):
            self.grant = task_delivery._file(index, self.ref)
            self.delivery = task_delivery.unread_grant(index, self.ref)["commitment"]
        self.base = ["settle-undelivered", *self.scope, *flags, *native_flags, "--agent-id", self.agent,
                     "--codex-rollout", str(self.child), "--expect-sha256", self.initial]

    def invoke(self, argv, *, error=False):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pool_cli.main(argv)
        self.assertEqual(2 if error else 0, code, err.getvalue())
        self.assertFalse((out if error else err).getvalue())
        return json.loads((err if error else out).getvalue())

    def review(self):
        review = {"schema_version": 1, "pm_id": self.f.pm, "target": self.f.target,
                  "claim_sha256": self.claim["previous_sha256"], "child_sha256": records.digest(self.child.read_bytes()),
                  "impact": "Checked changes and artifacts after the original child stopped."}
        impact = self.f.write("impact.json", review)
        return [*self.base, "--impact-review", impact["path"], "--impact-sha256", impact["sha256"]]

    def contact(self, method):
        key = "call_" + uuid4().hex
        short = self.agent.rsplit("/", 1)[-1]
        target = short if method == "followup_task" else self.agent
        arguments = {"target": target, "message": "opaque-native-message"}
        interaction = deepcopy(self.parents[2])
        interaction["payload"]["item"].update(kind="interacted", id=key)
        self.parents.extend([
            {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                "name": method, "arguments": json.dumps(arguments), "call_id": key}},
            {"type": "event_msg", "payload": {"type": "token_usage_record"}},
            interaction,
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": key, "output": ""}},
        ])
        message = deepcopy(self.children[2])
        message["payload"]["id"] = "amsg_" + uuid4().hex
        if method == "send_message":
            content = message["payload"]["content"][0]
            content["text"] = content["text"].replace("NEW_TASK", "MESSAGE")
        self.children.append(message)

    def followup(self, *, message=False, inventory=True):
        turn = str(uuid4())
        self.children.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}})
        self.contact("followup_task")
        if message:
            self.contact("send_message")
        answer = "Delivery unavailable on " + turn
        self.children.extend([
            {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "call_tool"}},
            {"type": "event_msg", "payload": {"type": "item_completed", "thread_id": self.startup["thread_id"],
                "turn_id": turn, "item": {"type": "CommandExecution", "exit_code": 127, "status": "failed"}}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "call_tool",
                "output": [{"type": "input_text", "text": "Process exited with code 127"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                "content": [{"type": "output_text", "text": answer}]}},
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn, "last_agent_message": answer}},
        ])
        completed = deepcopy(self.parents[4])
        completed["payload"]["item"]["id"] = "subagent-completed-" + turn
        self.parents.append(completed)
        if inventory:
            key = "call_inventory_" + uuid4().hex
            rows = [{"agent_name": "/root", "agent_status": "running"},
                    {"agent_name": self.agent, "agent_status": {"completed": answer}}]
            self.parents.extend([
                {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                    "name": "list_agents", "call_id": key, "arguments": "{}"}},
                {"type": "response_item", "payload": {"type": "function_call_output", "call_id": key,
                    "output": json.dumps({"agents": rows})}},
            ])
        self.write(self.parent, self.parents)
        self.write(self.child, self.children)

    def read(self):
        with patch.dict(os.environ, {"CODEX_THREAD_ID": self.startup["thread_id"]}):
            return task_delivery.read_task(self.f.root, self.f.pm, self.agent, self.f.request, "api", None,
                                           installed="codex", role="xy-backend", delivery_sha256=self.delivery)

    def preview(self):
        command = self.review()
        result = self.invoke(command)
        self.assertEqual(("review_ready", True, self.initial),
                         (result["status"], result["active"], self.f.sha))
        self.assertEqual(self.children[-1]["payload"]["turn_id"], result["evidence"]["child"]["turn_id"])
        self.assertNotIn("opaque-native-message", json.dumps(result))
        self.assertNotIn(self.delivery, json.dumps(result))
        return [*command, "--confirm-sha256", result["confirm_sha256"]]

    def active_task(self):
        resume = self.invoke(["resume-view", *self.scope[:4], "--request-id", self.f.request])
        return next(row for row in resume["in_flight"] if row["task_id"] == "api")

    def test_verification_cli_rejects_wrong_instance_unread_and_superseded_pack(self):
        ids = [*self.scope[2:4], *self.scope[6:], "--agent-id", self.agent]
        entry = self.invoke(["task-read", *self.scope[:2], *ids], error=True)
        self.assertEqual(("delivery_command_required", "unchanged"), (entry["reason"], entry["retained_state"]))

        def denied(command, *, current=True):
            out, err = StringIO(), StringIO()
            argv = ["qa_handoff_cli.py", command, *ids]
            if command == "run-verification":
                argv.extend(["--check-command", "fixture-build"])
            if command == "compose":
                argv.extend(["--input", "unread-decisions.json"])
            environ = ChainMap({"CODEX_THREAD_ID": self.startup["thread_id"] if current else self.f.owner},
                               task_delivery.os.environ)
            with (chdir(self.f.root), patch("sys.argv", argv),
                  patch.object(task_delivery, "os", SimpleNamespace(environ=environ)),
                  redirect_stdout(out), redirect_stderr(err)):
                code = qa_handoff_cli.main()
            self.assertEqual((2, ""), (code, out.getvalue()), err.getvalue())
            for private in (self.agent, str(self.f.root), self.delivery, self.startup["thread_id"], self.f.pm):
                self.assertNotIn(private, err.getvalue())
            error = json.loads(err.getvalue())
            self.assertEqual("blocked", error["status"])
            self.assertTrue(error["recovery"] and error["next_action"])
            return error

        before = self.grant.read_bytes()
        masked = denied("run-verification", current=False)
        self.assertEqual(("instance_unverified", "unchanged"), (masked["reason"], masked["retained_state"]))
        for action in ("run-verification", "check-verification", "compose"):
            error = denied(action)
            self.assertEqual(("not_read", "acceptance", "issued"),
                             (error["reason"], error["stage"], error["retained_state"]))
        self.assertEqual(before, self.grant.read_bytes())
        self.assertEqual("verified", self.read()["status"])
        self.assertEqual(masked, denied("run-verification", current=False))
        accepted = self.grant.read_bytes()
        self.update({"tasks": {"api": {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "Replace original scope"},
                                                    "source": "native:change"}}}})
        stale = denied("run-verification")
        self.assertEqual(("revision_changed", "refresh_bound_task"), (stale["reason"], stale["next_action"]))
        self.assertEqual(accepted, self.grant.read_bytes())

    def test_review_latest_encrypted_followup_and_replay(self):
        self.followup(message=True)
        self.followup(message=True)
        active = self.active_task()
        self.assertEqual(("issued", "settle-undelivered", self.claim["previous_sha256"]),
                         (active["delivery_status"], active["recovery_entry"], active["claim_sha256"]))
        before = {p: p.read_bytes() for p in self.grant.parent.rglob("*") if p.is_file()}
        submit = self.preview()
        self.assertEqual(before, {p: p.read_bytes() for p in self.grant.parent.rglob("*") if p.is_file()})
        self.parents.append({"type": "event_msg", "payload": {"type": "token_usage_record"}})
        self.write(self.parent, self.parents)
        result = self.invoke(submit)
        self.assertEqual(("withdrawn", "bound_undelivered", False, self.f.sha),
                         (result["status"], result["outcome"], result["active"], result["record_sha256"]))
        self.assertEqual(result, self.invoke(submit))
        graph = self.f.load()
        writer = self.f.writer()
        self.assertEqual(("WITHDRAWN", True, self.ref), (writer["state"], writer["agent_retired"], writer["agent_ref"]))
        self.assertEqual(submit[-1], writer["withdrawal"]["confirmation"]["evidence_sha256"])
        self.assertFalse(graph["active_paths"] or graph["active_semantic_locks"])
        self.assertNotIn("request_receipt", writer)
        current = self.invoke(["view", *self.scope[:4], *fixtures.SLOT_FLAGS])
        self.assertEqual((0, 0), (current["admission"]["active_subagents"], current["admission"]["active_writers"]))
        self.assertEqual("clear", current["codex_source_retention"]["status"])
        with self.assertRaises(TaskGraphError):
            self.read()
        self.assertEqual("withdrawn", self.invoke(self.creation, error=True)["status"])
        self.invoke([*submit[:-1], "0" * 64], error=True)

    def test_startup_only_and_incomplete_followup_keep_occupancy(self):
        self.invoke(self.review(), error=True)
        self.followup(inventory=False)
        self.assertIn("list_agents", self.invoke(self.review(), error=True)["error"])
        self.followup()
        turn = str(uuid4())
        variants = {
            "new incomplete turn": [*self.children, {"type": "event_msg", "payload": {
                "type": "task_started", "turn_id": turn}}],
            "interrupted turn": [*self.children, {"type": "event_msg", "payload": {
                "type": "turn_aborted", "turn_id": turn}}],
            "missing terminal": self.children[:-1],
            "tool exit alone": self.children[:-2],
            "completion without delivery": self.children[:-6] + self.children[-5:],
            "duplicate completion": [*self.children, self.children[-1]],
            "wrong receiving child": deepcopy(self.children),
            "unproven continuation": deepcopy(self.children),
        }
        variants["wrong receiving child"][-6]["payload"]["recipient"] = self.agent + "_other"
        variants["unproven continuation"][-6]["payload"]["content"].pop()
        for name, rows in variants.items():
            with self.subTest(name=name):
                self.write(self.child, rows)
                self.invoke(self.review(), error=True)
        self.assertEqual(self.initial, self.f.sha)

    def test_parent_evidence_must_match_latest_actual_recipient(self):
        self.followup()
        review = self.review()
        variants = {"missing interaction": self.parents[:7] + self.parents[8:],
                    "duplicate result": [*self.parents, self.parents[8]],
                    "later contact": [*self.parents, self.parents[5]],
                    "different thread": deepcopy(self.parents),
                    "different target": deepcopy(self.parents),
                    "wrong completion": deepcopy(self.parents),
                    "bad result": deepcopy(self.parents),
                    "running": deepcopy(self.parents),
                    "prior answer": deepcopy(self.parents)}
        variants["different thread"][7]["payload"]["item"]["agent_thread_id"] = str(uuid4())
        variants["different target"][5]["payload"]["arguments"] = json.dumps({"target": "/root/other", "message": "test"})
        variants["wrong completion"][-3]["payload"]["item"]["id"] = "subagent-completed-" + self.startup["turn_id"]
        variants["bad result"][8]["payload"]["output"] = "failed"
        for key, status in [("running", "running"), ("prior answer", {"completed": self.children[4]["payload"]["last_agent_message"]})]:
            output = variants[key][-1]["payload"]
            inventory = json.loads(output["output"])
            inventory["agents"][1]["agent_status"] = status
            output["output"] = json.dumps(inventory)
        for key, rows in variants.items():
            with self.subTest(key=key):
                self.write(self.parent, rows)
                self.invoke(review, error=True)
        self.write(self.parent, self.parents)
        with self.parent.open("ab") as stream:
            stream.write(b'{"type":"response_item","payload":')
        self.invoke(review, error=True)
        self.assertEqual((self.initial, "RUNNING"), (self.f.sha, self.f.writer()["state"]))

    def test_identity_current_claim_and_impact_are_required(self):
        self.followup()
        review = self.review()
        with patch.dict(os.environ, {"CODEX_THREAD_ID": self.startup["thread_id"]}):
            self.invoke(review, error=True)
        with patch.object(pool_cli, "packaged_host", return_value="claude"):
            self.invoke(review, error=True)
        for flag, wrong in [("--claim-sha256", "0" * 64), ("--expect-sha256", "0" * 64),
                            ("--agent-id", "/root/other"), ("--native-call-id", "call_unknown"),
                            ("--impact-sha256", "0" * 64), ("--codex-rollout", str(self.parent)),
                            ("--request-id", self.f.request + "_other")]:
            with self.subTest(flag=flag):
                self.invoke([*review, flag, wrong], error=True)
        impact = Path(review[review.index("--impact-review") + 1])
        data = json.loads(impact.read_bytes())
        impact.write_text(json.dumps({**data, "pm_id": "codex:" + str(uuid4())}))
        self.invoke([*review[:-1], records.digest(impact.read_bytes())], error=True)
        command = self.preview()
        self.followup()
        self.invoke(command, error=True)
        self.invoke([*self.review(), *command[-2:]], error=True)
        self.assertEqual(self.initial, self.f.sha)

    def test_changed_revision_or_unreliable_grant_never_releases(self):
        self.followup()
        submit = self.preview()
        for path in (self.grant, self.grant.with_suffix(".issued")):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_text("{}")
                self.invoke(submit, error=True)
                path.write_bytes(original)
        grant = records.decode(self.grant.read_bytes())
        task_pool._save(self.grant, {**grant, "facts": {**grant["facts"], "thread": str(uuid4())}})
        self.invoke(submit, error=True)
        task_pool._save(self.grant, grant)
        self.assertEqual(self.initial, self.f.sha)
        change = {"tasks": {"api": {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "Updated contract"}, "source": "native:change"}}}}
        self.update(change)
        revised = self.f.sha
        self.assertNotEqual(revised, self.initial)
        self.invoke(submit, error=True)
        self.invoke([*self.review(), "--expect-sha256", revised], error=True)
        self.assertEqual((revised, "RUNNING"), (self.f.sha, self.f.writer()["state"]))
        self.assertEqual("unavailable", self.active_task()["delivery_status"])
        for _ in range(2):  # 修订换发和同版重试都只能继续签收。
            task_delivery.refresh(self.f.root, self.f.pm, self.agent, self.f.request, "api", None, installed="codex")
            active = self.active_task()
            self.assertEqual(("issued", "read_bound_task", ["task_read"]),
                             (active["delivery_status"], active["next_action"], active["missing"]))
            self.assertTrue({"recovery_entry", "recovery_requires", "claim_sha256"}.isdisjoint(active))

    def update(self, change):
        return cli.publish_task_update(self.f.original, self.f.root, self.f.load(), records.read_record(self.f.original),
                                       self.f.sha, change)

    def test_racing_task_read_wins_after_observation(self):
        self.followup()
        submit = self.preview()
        observe = delivery_recovery._observe

        def read_after_observation(*args, **kwargs):
            observation = observe(*args, **kwargs)
            with ThreadPoolExecutor(max_workers=1) as worker:
                self.assertEqual("verified", worker.submit(self.read).result(timeout=10)["status"])
            return observation

        with patch.object(delivery_recovery, "_observe", side_effect=read_after_observation):
            self.invoke(submit, error=True)
        self.invoke(self.review(), error=True)
        self.assertEqual((self.initial, "RUNNING"), (self.f.sha, self.f.writer()["state"]))
        self.assertTrue(records.decode(self.grant.read_bytes())["accepted"])

    def test_only_the_original_withdrawal_cas_releases_the_task(self):
        self.followup()
        submit = self.preview()
        forged = {"tasks": {"api": {"release_claim": {"agent_ref": self.ref,
                  "previous_sha256": self.claim["previous_sha256"], "outcome": "bound_undelivered",
                  "evidence_sha256": submit[-1]}}}}
        with self.assertRaisesRegex(TaskGraphError, "current PM task pool"):
            self.update(forged)
        with patch.object(records, "publish", side_effect=OSError("interrupted publication")):
            self.assertIn("interrupted publication", self.invoke(submit, error=True)["error"])
        self.assertEqual(self.initial, self.f.sha)
        saved = delivery_recovery._archive(self.grant.with_name("index.json"), submit[-1])
        self.assertTrue(saved.is_file())
        original = records.publish

        def interrupted(*args, **kwargs):
            original(*args, **kwargs)
            raise OSError("lost publication response")

        with patch.object(records, "publish", side_effect=interrupted):
            self.assertEqual("withdrawn", self.invoke(submit)["status"])
        with self.assertRaises(TaskGraphError):
            self.read()
        saved.write_text("{}")
        self.invoke(submit, error=True)
        self.assertEqual("WITHDRAWN", self.f.writer()["state"])

    def test_contact_after_review_during_publication_blocks_cas(self):
        self.followup()
        submit = self.preview()
        save = task_pool._save

        def late_contact(path, value):
            save(path, value)
            if path.name.startswith("codex-undelivered-"):
                self.contact("followup_task")
                self.write(self.parent, self.parents)

        with patch.object(task_pool, "_save", side_effect=late_contact):
            self.invoke(submit, error=True)
        self.assertEqual(self.initial, self.f.sha)
        self.assertEqual("verified", self.read()["status"])
