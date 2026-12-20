"""验证真实宿主驱动在发出合成授权前的范围约束。此处不启动宿主。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

from scripts.verify_recovery_hosts import (
    ADDITIONS, CLEANUP, DETACH, SIBLING, TASKS, authorization, check_discovery, checked_calls, detach_authorization,
    detach_targets, focused_cleanup, followup, lifecycle_original, native_id, save,
    revision_patch, scoped_authorization, scoped_original, snapshot, target, waited,
)


class NativeIdentityTest(unittest.TestCase):
    def test_empty_post_delivery_wait_does_not_reuse_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "parent.jsonl"

            def event(tool, states):
                item = dict(type="CollabAgentToolCall", tool=tool, status="completed",
                            receiver_thread_ids=list(states), agents_states=states)
                with path.open("a") as stream:
                    print(json.dumps(dict(type="event_msg", payload=dict(type="item_completed", item=item))), file=stream)

            startup = {"child": {"completed": "READY"}}
            event("wait", startup)
            event("send_input", startup)
            event("wait", {})
            self.assertFalse(waited(path, "child"))
            event("wait", {"child": {"completed": "RECEIVED"}})
            self.assertTrue(waited(path, "child"))
            self.assertFalse(waited(path, "child", 2))
            event("send_input", startup)
            event("wait", {"child": {"completed": "REV1=59"}})
            self.assertTrue(waited(path, "child", 2))
            self.assertFalse(waited(path, "child"))

    def test_denied_stop_read_is_distinct_from_execution(self):
        command = "/bin/bash -p /fixture/plugins/xy-harness read resume-view"
        calls = [("a", "./bind", False), ("b", command, True)]
        self.assertEqual(1, checked_calls("./bind", calls, {"a": False, "b": True}, {"b"}))
        for results, denied in (({"a": False, "b": False}, set()), ({"a": False}, {"b"}),
                                ({"a": True, "b": True}, {"b"})):
            with self.assertRaises(ValueError):
                checked_calls("./bind", calls, results, denied)
        with self.assertRaises(ValueError):
            checked_calls("./bind", [calls[0], ("b", command, False)], {"a": False, "b": True}, {"b"})

    def test_only_native_session_can_authorize_the_step(self):
        for host, key in (("claude", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_THREAD_ID")):
            with self.subTest(host=host):
                self.assertEqual("current", native_id(host, "current", {key: "current"}))
                for env in ({}, {key: ""}, {key: "old"}):
                    with self.assertRaises(ValueError):
                        native_id(host, "current", env)


class RecoveryHostScopeTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.project = Path(work.name)
        rows = []
        for name in TASKS:
            path = "src/" + name + ".py"
            save(self.project / (name + ".json"), lifecycle_original(name, path))
            task = dict(task_id=name, reason="unread" if name == TASKS[0] else "unbound",
                        paths=[path], locks=[name])
            rows.append(dict(request_id=name, tasks=[task]))
        self.before = snapshot(self.project)
        for row in rows:
            row["sha256"] = self.before[row["request_id"]]
        self.preview = dict(status="preview", records=rows, retained=[], automatic=[],
                            user_message=CLEANUP)

    def test_exact_user_message_only_for_original_snapshot(self):
        self.preview["records"].reverse()
        self.assertEqual(self.preview["user_message"], authorization(self.preview, self.before))
        # 观察与发送之间的原件变化不能从旧快照推导出新授权。
        path = self.project / (TASKS[0] + ".json")
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            authorization(self.preview, snapshot(self.project))

    def test_focused_cleanup_never_authorizes_sibling_or_unsigned_worker(self):
        owner = "1" * 64
        for name, count, reason in zip(TASKS, (7, 3, 6), ("terminal", "unbound", "unbound")):
            graph = scoped_original(name)
            task, *siblings = graph["tasks"]
            self.assertEqual(count, len(task["owned_paths"]))
            if name == TASKS[2]:
                sibling, = siblings
                self.assertEqual((name, SIBLING), (sibling["request_id"], sibling["id"]))
                self.assertEqual(target(self.project, name)[:-1], target(self.project, SIBLING)[:-1])
                self.assertTrue(set(task["owned_paths"]).isdisjoint(sibling["owned_paths"]))
            path = self.project / (name + ".json")
            path.write_text(json.dumps(graph))
            before = snapshot(self.project)
            item = dict(task_id=name, reason=reason, paths=task["owned_paths"], locks=[name])
            row = dict(request_id=name, owner=owner, sha256=before[name], tasks=[item])
            preview = self.preview | dict(records=[row], qa_accepted=False)
            self.assertEqual(preview["user_message"], scoped_authorization(preview, before, name, owner))
            for change in (dict(owner="2" * 64), dict(sha256="0" * 64), dict(tasks=[item, item | dict(task_id=SIBLING)]),
                           dict(tasks=[item | dict(reason="unread")]), dict(tasks=[item | dict(paths=["src"])])):
                with self.subTest(name=name, change=change), self.assertRaises(ValueError):
                    scoped_authorization(preview | dict(records=[row | change]), before, name, owner)
            for change in (dict(qa_accepted=True), dict(automatic=[item]), dict(retained=[item])):
                with self.assertRaises(ValueError):
                    scoped_authorization(preview | change, before, name, owner)

    def test_no_confirmation_for_ambiguous_or_expanded_scope(self):
        for change in ({"task_id": "different"}, {"reason": "terminal"}, {"locks": ["shared"]},
                       {"paths": ["src"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                preview = deepcopy(self.preview)
                preview["records"][0]["tasks"][0].update(change)
                authorization(preview, self.before)
        rows = self.preview["records"]
        for change in ({"records": rows + [rows[0]]}, {"records": rows[1:]}, {"retained": rows},
                       {"automatic": rows}, {"user_message": CLEANUP + " " + "b" * 64},
                       {"user_message": "另一项指令 " + "a" * 64}):
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                authorization(self.preview | change, self.before)

    def test_discovery_after_detach_only_independent_records_become_movable(self):
        owner = "a" * 64
        rows = []
        for name in TASKS:
            members = [dict(task_id=task["id"], state="RUNNING", file_protection=True, management_revoked=False)
                       for task in scoped_original(name)["tasks"]]
            rows.append(dict(request_id=name, tasks=members, owner_sha256=owner,
                             next_action="inspect", sha256=self.before[name]))
        view = dict(status="observed", records=rows, retained=[], qa_accepted=False)
        check_discovery(view, owner, self.before)
        for i, row in enumerate(rows):
            row["tasks"][0].update(state="DECLARED", file_protection=False)
            if len(row["tasks"]) == 1:
                row.update(owner_sha256=str(i) * 64, next_action="continue")
        check_discovery(view, owner, self.before, released=True)
        for change in (dict(next_action="continue"), dict(owner_sha256="b" * 64),
                       dict(tasks=[rows[-1]["tasks"][0]])):
            with self.assertRaises(ValueError):
                check_discovery(view | dict(records=rows[:2] + [rows[-1] | change]), owner, self.before, released=True)
        rows[-1]["tasks"][1]["file_protection"] = False
        with self.assertRaises(ValueError):
            check_discovery(view, owner, self.before, released=True)

    def test_native_additions_apply_once_in_order_without_replacing_prior_receipts(self):
        from lib.harness.task_graph.task_intent import apply_control

        task, = scoped_original(TASKS[0])["tasks"]
        task.update(state="RUNNING", agent_ref=dict(host="codex", agent_id="child"))
        evidence = list(task["acceptance_evidence"])
        with self.assertRaises(ValueError):
            revision_patch(task, 2, "native:second")
        for revision in (1, 2):
            source = f"native:turn-{revision}"
            patch = revision_patch(task, revision, source)["tasks"][task["id"]]["revise"]
            for _ in range(2):
                apply_control(task, "revise", patch, record_sha=None)
            self.assertEqual(revision, task["task_revision"])
            self.assertEqual(list(ADDITIONS[:revision]), task["input_contracts"][:-1])
            self.assertEqual(evidence, task["acceptance_evidence"][:-1])
            evidence = task["acceptance_evidence"]

    def test_codex_v1_followup_revises_held_slot_and_propagates_refresh_refusal(self):
        from lib.harness.task_graph.task_intent import apply_control

        work = self.project
        project = work / "project"
        project.mkdir()
        name = TASKS[1]
        save(work / "selection.json", name)
        save(work / "recover-status.json", {"active": "fixture"})
        save(project / "bind-done.json", {"pm": "codex:original"})
        (project / "new-agent").write_text("child")
        graph = scoped_original(name)
        task, = graph["tasks"]
        task.update(state="RUNNING", agent_ref=dict(host="codex", agent_id="child"))
        record = project / (name + ".json")
        save(record, graph)
        calls = []

        def update(cmd, **kwargs):
            calls.append("update")
            self.assertEqual(str(record), str(cmd[cmd.index("--input") + 1]))
            expected = hashlib.sha256(record.read_bytes()).hexdigest()
            self.assertEqual(expected, cmd[cmd.index("--expect-sha256") + 1])
            fields = json.loads(cmd[-1].read_bytes())["tasks"][name]["revise"]
            apply_control(task, "revise", fields, record_sha=expected)
            record.write_text(json.dumps(graph))
            result = dict(updated=True, sha256=hashlib.sha256(record.read_bytes()).hexdigest())
            return CompletedProcess(cmd, 0, json.dumps(result).encode())

        def pool(tag, action, *args, **kwargs):
            calls.append(action)
            revision = task["task_revision"]
            if action == "record-intake":
                return dict(status="recorded", disposition=dict(revision=revision))
            self.assertEqual(("child", name, name), tuple(args[args.index(key) + 1]
                             for key in ("--agent-id", "--request-id", "--task-id")))
            if action == "task-refresh":
                if revision == 2:
                    raise ValueError("execution_not_resumed")
                return dict(status="bound")
            self.assertEqual("task-ack", action)
            ack = dict(agent_ref=task["agent_ref"], revision=revision,
                       ack_source=args[args.index("--ack-source") + 1], delivery_source="fixture")
            apply_control(task, "ack_revision", ack, record_sha=None)
            record.write_text(json.dumps(graph))
            return dict(status="acknowledged", record_sha256=hashlib.sha256(record.read_bytes()).hexdigest())

        with patch("scripts.verify_recovery_hosts.subprocess.run", side_effect=update):
            followup(work, "codex", "codex:new", "revise1", {}, pool)
            save(project / "observed1.json", dict(agent="child", revision=1, source="fixture:first"))
            followup(work, "codex", "codex:new", "ack1", {}, pool)
            with self.assertRaisesRegex(ValueError, "execution_not_resumed"):
                followup(work, "codex", "codex:new", "revise2", {}, pool)
        self.assertEqual(["update", "record-intake", "task-refresh", "task-ack",
                          "update", "record-intake", "task-refresh"], calls)

    def test_batch_detach_exact_three_preserves_live_sibling(self):
        owner = hashlib.sha256(b"synthetic").hexdigest()
        save(self.project / "bind-done.json", dict(pm="synthetic"))
        agent = dict(host="codex", agent_id="other")
        save(self.project / "protected.json", dict(agent_ref=agent))
        rows = []
        for name in TASKS:
            graph = scoped_original(name)
            task, *siblings = graph["tasks"]
            if siblings:
                sibling, = siblings
                sibling.update(state="RUNNING", agent_ref=agent)
                graph.update(active_paths=sibling["owned_paths"], active_semantic_locks=sibling["semantic_locks"])
            (self.project / (name + ".json")).write_text(json.dumps(graph))
            item = dict(task_id=name, reason="terminal" if name == TASKS[0] else "unbound",
                        paths=task["owned_paths"], locks=[name])
            rows.append(dict(request_id=name, owner=owner, tasks=[item]))
        before = snapshot(self.project)
        for row in rows:
            row.update(sha256=before[row["request_id"]])
        preview = self.preview | dict(records=rows[::-1], user_message=DETACH, qa_accepted=False)
        self.assertEqual([dict(owner_sha256=owner, request_id=n, task_id=n) for n in TASKS], detach_targets(owner))
        for change in (dict(records=rows[:2] + [rows[1]]), dict(user_message=DETACH + " " + owner),
                       dict(records=rows[:2] + [rows[2] | dict(owner="other")]),
                       dict(records=rows[:2] + [rows[2] | dict(tasks=[dict(task_id=SIBLING)])])):
            with self.assertRaises(ValueError):
                detach_authorization(preview | change, before, owner)
        calls = []

        def execute(action, message=None):
            calls.append((action, message))
            if action == "preview":
                save(self.project / "preview.json", preview)
                return
            for name in TASKS:
                with (self.project / (name + ".json")).open("a") as stream:
                    stream.write("\n")
            after = snapshot(self.project)
            for row in rows:
                name = row["request_id"]
                row.update(sha256=after[name], parked=name != TASKS[2])
            save(self.project / "cleanup.json", preview | dict(status="cleaned"))

        result = focused_cleanup(self.project, execute, before, detach=True)
        self.assertEqual([("preview", None), ("confirm", "确认授权本项目强制解绑所列旧领取")], calls)
        self.assertEqual(snapshot(self.project), result)
