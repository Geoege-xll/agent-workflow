"""Isolated state451 storage, native authorization and material reuse acceptance."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import random
import shutil
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from lib.harness.dispatch import plan_objects, private_storage, session_flow, session_inception
from lib.hosts import pm_inputs
from lib.runtime import record_io, safe_text
from lib.runtime.contracts import TaskGraphError
from plugins import runtime_store
from tests.harness.dispatch import test_session_authorization as authorization_fixture
from tests.harness.dispatch import test_session_flow as flow_fixture
from tests.harness.dispatch import test_session_native as native_fixture


class PrivatePlanTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="state451 "))).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.data = self.home / "private"
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.data))
        self.pm = "codex:state451"
        with session_flow._plan(self.root, self.pm, write=True):
            pass
        self.path = session_flow.location(self.root, self.pm) / "plan.json"

    def size(self):
        files = [path for path in self.path.parent.iterdir() if path.is_file()]
        files.extend((self.path.parent / "plan-objects").iterdir())
        return sum(path.stat().st_size for path in files), max(path.stat().st_size for path in files), len(files)

    def test_history_beyond_old_total_limit_and_small_changes_are_deduplicated(self):
        rng = random.Random(451)
        # 17 个不同的 4 MiB 原件，使实际不可变存储而非仅物化 JSON 超过旧上限。
        archives = [dict(delivery=dict(content=b64encode(rng.randbytes(3 * 1024 * 1024)).decode()), status="closed")
                    for _ in range(17)]
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["history"] = archives
            state["tasks"]["A"] = dict(status="closed", delivery=archives[-1]["delivery"])
            save()
        first, largest, count = self.size()
        self.assertGreater(first, private_storage.MAX_PLAN_BYTES)
        self.assertLessEqual(largest, private_storage.MAX_INDEX_BYTES)
        self.assertLess(self.path.stat().st_size, 4096)
        original = self.path.read_bytes()
        with session_flow._plan(self.root, self.pm, write=True) as (loaded, save):
            self.assertEqual(archives, loaded["history"])
            save()
        self.assertEqual((first, largest, count), self.size())
        self.assertEqual(original, self.path.read_bytes())
        with session_flow._plan(self.root, self.pm, write=True) as (loaded, save):
            loaded["tasks"]["A"]["status"] = "queued"
            loaded["history"].append(deepcopy(loaded["history"][-1]))
            save()
        second, _, next_count = self.size()
        self.assertLess(second - first, 32 * 1024)
        self.assertLess(next_count - count, 16)
        restored = private_storage.read_plan(self.path)
        self.assertEqual(archives + [archives[-1]], restored["history"])
        self.assertEqual("queued", restored["tasks"]["A"]["status"])
        print(f"state451 storage unique={first} bytes max_object={largest} files={count}; "
              f"one current edit + duplicate history added={second-first} bytes files={next_count-count}")

    def test_migration_reads_legacy_ordinary_and_large_without_writing(self):
        with session_flow._plan(self.root, self.pm, write=True) as (state, _):
            state["history"].append(dict(snapshot="old"))
        for size in (64, private_storage.MAX_PLAN_BYTES - 4096):
            state["history"][0]["snapshot"] = "x" * size
            legacy = plan_objects.body(state)
            self.assertLessEqual(len(legacy), private_storage.MAX_PLAN_BYTES)
            private_storage.store_bytes(self.path, legacy)
            with session_flow._plan(self.root, self.pm, write=False, require_existing=True) as (loaded, save):
                self.assertEqual(state, loaded)
                self.assertIsNone(save)
            self.assertEqual(legacy, self.path.read_bytes())
            self.assertFalse((self.path.parent / "plan-objects").exists())
        with session_flow._plan(self.root, self.pm, write=True) as (loaded, save):
            self.assertEqual(state, loaded)
            save()
        self.assertEqual(state, private_storage.read_plan(self.path))
        self.assertLess(self.path.stat().st_size, 4096)
        with self.assertRaisesRegex(TaskGraphError, "downgrade refused"):
            private_storage.read_plan(self.path, supports_objects=False)
        # 已迁移的原件不能被旧单体正文悄悄覆盖。
        pointer = self.path.read_bytes()
        private_storage.store_bytes(self.path, legacy)
        with self.assertRaisesRegex(TaskGraphError, "cannot fall back"):
            private_storage.read_plan(self.path)
        private_storage.store_bytes(self.path, pointer)
        self.assertEqual(state, private_storage.read_plan(self.path))
        oversized = self.path.with_name("oversized.json")
        with oversized.open("wb") as stream:
            stream.truncate(private_storage.MAX_PLAN_BYTES + 1)
        oversized.chmod(0o600)
        with self.assertRaisesRegex(TaskGraphError, "safe size limit"):
            private_storage.read_plan(oversized)

    def test_failed_publication_preserves_old_commit_and_retry_is_idempotent(self):
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["history"].append(dict(delivery="old"))
            save()
        original = self.path.read_bytes()
        old = private_storage.read_plan(self.path)
        def fail(path, body):
            self.assertEqual(self.path, path)
            self.assertEqual(old, private_storage.read_plan(self.path))
            raise OSError("interrupted pointer")
        with patch.object(private_storage, "store_bytes", side_effect=fail):
            with self.assertRaisesRegex(OSError, "interrupted pointer"):
                with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                    state["history"].append(dict(delivery="new"))
                    save()
        after_failure = self.size()[0]
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(old, private_storage.read_plan(self.path))
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["history"].append(dict(delivery="new"))
            save()
        self.assertEqual(after_failure, self.size()[0])
        self.assertEqual([dict(delivery="old"), dict(delivery="new")], private_storage.read_plan(self.path)["history"])
        with self.assertRaisesRegex(TaskGraphError, "immutable"):
            with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                state["history"][0]["delivery"] = "rewrite"
                save()

    def test_first_fence_failure_and_missing_commit_fail_closed(self):
        marker = self.path.with_name(self.path.name + ".committed")
        replace = os.replace

        def fail_marker(source, target):
            if Path(target) == marker:
                raise OSError("interrupted initial fence")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=fail_marker):
            with self.assertRaisesRegex(OSError, "initial fence"):
                with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                    state["history"].append(dict(delivery="unpublished"))
                    save()
        self.assertIsNone(private_storage.read_plan(self.path))
        self.assertFalse((self.path.parent / "plan-objects").exists())
        self.assertFalse(list(self.path.parent.glob(".private-write-*")))
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["history"].append(dict(delivery="published"))
            save()
        pointer = self.path.read_bytes()
        marker_raw = marker.read_bytes()
        marker.unlink()
        with self.assertRaisesRegex(TaskGraphError, "ownership marker"):
            private_storage.read_plan(self.path)
        self.path.unlink()
        for action in (lambda: private_storage.read_plan(self.path),
                       lambda: runtime_store._check_workflows(self.data)):
            with self.assertRaisesRegex((TaskGraphError, RuntimeError), "missing original committed"):
                action()
        private_storage.store_bytes(marker, marker_raw)
        private_storage.store_bytes(self.path, pointer)
        self.assertEqual([dict(delivery="published")], private_storage.read_plan(self.path)["history"])

    def test_first_pointer_crash_does_not_reinitialize_from_orphan_objects(self):
        replace = os.replace

        def fail_pointer(source, target):
            if Path(target) == self.path:
                raise OSError("interrupted initial pointer")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=fail_pointer):
            with self.assertRaisesRegex(OSError, "initial pointer"):
                with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                    state["history"].append(dict(delivery="orphan"))
                    save()
        self.assertFalse(self.path.exists())
        self.assertTrue((self.path.parent / "plan-objects").is_dir())
        self.assertFalse(list(self.path.parent.glob(".private-write-*")))
        with self.assertRaisesRegex(TaskGraphError, "missing original committed"):
            with session_flow._plan(self.root, self.pm, write=True):
                self.fail("missing pointer must not create an empty plan")
        with self.assertRaisesRegex(RuntimeError, "missing original committed"):
            runtime_store._check_workflows(self.data)

    def test_legacy_pointer_publication_failure_keeps_old_commit(self):
        with session_flow._plan(self.root, self.pm, write=True) as (state, _):
            state["history"].append(dict(delivery="legacy"))
        legacy = plan_objects.body(state)
        private_storage.store_bytes(self.path, legacy)
        replace = os.replace

        def fail_pointer(source, target):
            if Path(target) == self.path:
                raise OSError("interrupted legacy migration")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=fail_pointer):
            with self.assertRaisesRegex(OSError, "legacy migration"):
                with session_flow._plan(self.root, self.pm, write=True) as (restored, save):
                    restored["history"].append(dict(delivery="new"))
                    save()
        self.assertEqual(legacy, self.path.read_bytes())
        self.assertEqual(state, private_storage.read_plan(self.path))
        self.assertFalse(list(self.path.parent.glob(".private-write-*")))

    def test_locked_concurrent_transactions_never_lose_old_history(self):
        with session_flow._plan(self.root, self.pm, write=True) as (_, save):
            save()
        entered, waiting, release = Event(), Event(), Event()
        def first():
            with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                state["history"].append(dict(generation=1))
                entered.set()
                self.assertTrue(release.wait(4))
                save()
        def second():
            waiting.set()
            with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                self.assertEqual([dict(generation=1)], state["history"])
                state["history"].append(dict(generation=2))
                save()
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(first)
            self.assertTrue(entered.wait(4))
            two = pool.submit(second)
            self.assertTrue(waiting.wait(4))
            self.assertEqual([], private_storage.read_plan(self.path)["history"])
            release.set()
            one.result(timeout=8)
            two.result(timeout=8)
        self.assertEqual([dict(generation=1), dict(generation=2)], private_storage.read_plan(self.path)["history"])

    def test_tamper_missing_cross_plan_and_links_fail_closed(self):
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["history"].append(dict(snapshot="old"))
            save()
        pointer = json.loads(self.path.read_bytes())
        directory = self.path.parent / "plan-objects"
        original = directory / pointer["history"]
        content = original.read_bytes()
        for mode in ("altered", "missing", "symlink", "hardlink"):
            with self.subTest(mode=mode):
                outside = self.home / "outside"
                private_storage.store_bytes(outside, content)
                original.unlink()
                if mode == "altered":
                    private_storage.store_bytes(original, b"[]")
                elif mode == "symlink":
                    original.symlink_to(outside)
                elif mode == "hardlink":
                    os.link(outside, original)
                with self.assertRaises((ValueError, OSError)):
                    private_storage.read_plan(self.path)
                original.unlink(missing_ok=True)
                private_storage.store_bytes(original, content)
        foreign = self.home / "other"
        shutil.copytree(self.path.parent, foreign)
        with self.assertRaisesRegex(TaskGraphError, "ownership|unverified"):
            private_storage.read_plan(foreign / "plan.json")
        original_pointer = self.path.read_bytes()
        pointer["history"] = "../../outside"
        private_storage.store_bytes(self.path, plan_objects.body(pointer))
        with self.assertRaisesRegex(TaskGraphError, "unverified"):
            private_storage.read_plan(self.path)
        private_storage.store_bytes(self.path, original_pointer)
        self.path.unlink()
        with self.assertRaisesRegex(TaskGraphError, "missing original committed"):
            private_storage.read_plan(self.path)

    def test_upgrade_checks_current_joint_status_and_old_target_compatibility(self):
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"] = dict(status="closed", integration=dict(status="reviewing"))
            state["history"].append(dict(status="writing"))
            save()
        old = self.home / "legacy-package"
        old.mkdir()
        with self.assertRaisesRegex(RuntimeError, "不兼容"):
            runtime_store._check_workflows(self.data, target=old)
        with self.assertRaisesRegex(RuntimeError, "在途"):
            runtime_store._check_workflows(self.data)
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["integration"]["status"] = "accepted"
            save()
        runtime_store._check_workflows(self.data)
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["recover_guard"] = {"owner": "still active"}
            save()
        with self.assertRaisesRegex(RuntimeError, "保护未恢复"):
            runtime_store._check_workflows(self.data)

    def test_legacy_history_without_current_tasks_retains_old_runtime_sources(self):
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state.pop("runtime_origins_complete")
            state["history"].append(dict(status="closed", approval=dict(key="original")))
            save()
        references, legacy = runtime_store._check_workflows(self.data, host="codex")
        self.assertFalse(references)
        self.assertTrue(legacy)

    def test_retained_source_verification_and_upgrade_preserve_exact_origin(self):
        # 小型隔离包结构夹具；验证真正的来源摘要及维护入口，无打包或安装。
        store = self.data / "runtime"
        store.mkdir(mode=0o700)
        def origin(label, current=False):
            host, version = "codex", "0.4.51"
            native = ".codex-plugin/plugin.json"
            files = {
                "plugins/runtime_store.py": label.encode(),
                "plugins/source_pack.py": (label + " source").encode(),
                "lib/python_runtime.sh": b"fixture",
                "lib/harness/dispatch/session_flow.py": b"fixture",
                "workflow-sources.json": b"{}",
                "product/PLUGIN_VERSION": (version + "\n").encode(),
                "plugins/host-adapter.json": plan_objects.body(dict(schema_version=1, host=host, manifest_target=native)),
                native: plan_objects.body(dict(name="xy-workflow", version=version)),
            }
            if current:
                files["lib/harness/dispatch/plan_objects.py"] = b"fixture"
            sources = plan_objects.body(dict(schema_version=1, host=host, product="workflow-core",
                plugin_name="xy-workflow", plugin_version=version,
                payload_sha256={name: record_io.digest(raw) for name, raw in files.items()}))
            sha = record_io.digest(sources)
            manifest = plan_objects.body(dict(schema_version=1, status="BUILD_VERIFIED", runtime_verified=False,
                source=dict(dirty=True, revision="a" * 40, tree_sha256=record_io.digest(label.encode())),
                channel="stable", versions={"workflow": version, "native-config": version},
                version_sources=dict.fromkeys(("workflow", "native-config"), "product/PLUGIN_VERSION"),
                runtime_sources_sha256={host: sha}, artifacts=[dict(host=host, kind="plugin", product="workflow",
                    path=f"workflow/xy-workflow-{host}-{version}.zip", version=version, sha256="b" * 64)]))
            pin = record_io.digest(manifest)
            folder = store / pin
            root = folder / host
            root.mkdir(parents=True, mode=0o700)
            for name, raw in {**files, "sources.json": sources}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            (folder / "candidate-manifest.json").write_bytes(manifest)
            return pin, root, sha
        old, old_root, sha = origin("retained")
        current, current_root, _ = origin("current", current=True)
        with session_flow._plan(self.root, self.pm, write=True) as (plan, save):
            plan["tasks"]["A"] = dict(status="closed")
            plan["runtime_origins"][str(old_root)] = sha
            save()
        active = dict(host="codex", active=current, previous=old, retained=[old, current], entries={})
        runtime_store._write_pointer(store, active)
        with patch.dict(os.environ, PLUGIN_DATA=str(self.data)):
            runtime_store.verify_retained_package(old_root, "codex", active=current_root)
            references = set()
            with runtime_store._upgrade_guard(store, store / current, active, {}, "codex", origins=references):
                self.assertEqual({(str(old_root), sha)}, references)
            keep = runtime_store._cleanup_plan(store, active, ("codex", None, None), references, None, old)[0]
            self.assertEqual("referenced", keep[old])
            (old_root / "plugins/source_pack.py").write_bytes(b"altered")
            with self.assertRaises(RuntimeError):
                runtime_store.verify_retained_package(old_root, "codex", active=current_root)
            with self.assertRaises(RuntimeError), runtime_store._upgrade_guard(store, store / current, active, {}, "codex"):
                self.fail("corrupt original source allowed upgrade")


class AuthorizationTest(unittest.TestCase):
    def fixture(self):
        item = authorization_fixture.AuthorizationTest()
        item.setUp()
        self.addCleanup(item.doCleanups)
        return item

    def test_native_decisions_and_negative_history_on_both_hosts(self):
        fixture = self.fixture()
        for host in ("codex", "claude"):
            fixture.session(host)
            fixture.turn("讨论星河看板")
            proposal = fixture.change("propose", task=fixture.task)
            self.assertEqual("needs_inception", proposal["authorization"])
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a")
            fixture.turn("请实现星河看板前等待我确认后再开工")
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a")
            fixture.turn("好，按这个方案开工")
            with self.assertRaisesRegex(TaskGraphError, "intervening"):
                fixture.change("authorize", id="task-a")
            self.assertFalse(fixture.state()["consumed"])
            fixture.turn("请实现星河看板")
            fixture.change("propose", task=fixture.task)
            self.assertEqual("queued", fixture.change("authorize", id="task-a")["status"])
            approved = fixture.state()["tasks"]["task-a"]["approval"]
            self.assertEqual("请实现星河看板", approved["decision"]["input"]["input"])
            self.assertEqual(approved["key"], approved["decision"]["input"]["current"])
            self.assertEqual([approved["key"]], fixture.state()["consumed"])
            with self.assertRaises(TaskGraphError):
                session_inception.verify(fixture.root, fixture.pm, dict(approved["scope"], paths=["outside"]), approved)
            fixture.turn("撤回星河看板的授权")
            with self.assertRaisesRegex(TaskGraphError, "withdrawn"):
                session_inception.verify_current_decision(fixture.root, fixture.pm, fixture.state()["tasks"]["task-a"], fixture.state()["tasks"])

    def test_ordered_batch_and_changed_scope_and_unknown_fake_inputs(self):
        fixture = self.fixture()
        fixture.turn("讨论两个任务")
        specs = [fixture.task, fixture.other]
        proposal = fixture.change("propose", tasks=specs)
        fixture.turn("确认全部立项")
        with self.assertRaises(TaskGraphError):
            fixture.change("authorize", ids=list(reversed(proposal["ids"])))
        self.assertFalse(fixture.state()["consumed"])
        fixture.change("authorize", ids=proposal["ids"])
        saved = fixture.state()
        self.assertEqual(set(proposal["ids"]), set(saved["tasks"]))
        self.assertEqual(1, len(saved["consumed"]))
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            state["tasks"]["task-a"]["status"] = "failed"
            save()
        fixture.turn("请实现星河看板")
        changed = dict(fixture.task, revision=2, paths=["src/other"])
        newer = fixture.change("propose", task=changed)
        self.assertEqual("needs_inception", newer["authorization"])
        with self.assertRaises(TaskGraphError):
            fixture.change("authorize", id="task-a")
        with self.assertRaises(TaskGraphError):
            fixture.change("propose", task=dict(changed, decision={"approved": True}))
        fixture.turn("好，按这个新的范围开始吧")
        fixture.change("authorize", id="task-a")
        self.assertEqual(["src/other"], fixture.state()["tasks"]["task-a"]["paths"])
        self.assertEqual(2, len(fixture.state()["consumed"]))

    def test_negative_direct_input_and_path_and_high_impact_scope_cannot_be_self_authorized(self):
        fixture = self.fixture()
        for text, spec in (
            ("讨论星河看板开发方案", fixture.task),
            ("‘请实现星河看板’", fixture.task),
            ("请实现星河看板，只修改 src/a，不修改 src/b", dict(fixture.task, paths=["src/a", "src/b"])),
            ("请实现星河看板，不要git push", dict(fixture.task, commands=["git push"])),
        ):
            fixture.session("codex")
            fixture.turn(text)
            proposal = fixture.change("propose", task=spec)
            self.assertEqual("needs_inception", proposal["authorization"])
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a")
            self.assertFalse(fixture.state()["consumed"])
        fixture.session("codex")
        fixture.turn("讨论星河看板")
        fixture.change("propose", task=fixture.task)
        fixture.turn("不同意")
        fixture.turn("好，按之前的方案开始吧")
        with self.assertRaisesRegex(TaskGraphError, "intervening"):
            fixture.change("authorize", id="task-a")

    def show_question(self, fixture, prompt, *, spoof=False):
        from uuid import uuid4
        host, owner = fixture.pm.split(":")
        if host == "codex":
            fixture.append(dict(type="message", role="assistant", content=[dict(type="output_text", text=prompt)],
                                **({"agent_id": "foreign"} if spoof else {})))
        else:
            fixture.append_claude(dict(type="assistant", uuid=str(uuid4()), sessionId=owner,
                                       cwd=str(fixture.root), isSidechain=False,
                                       message=dict(role="assistant", content=[dict(type="text", text=prompt)]),
                                       **({"agentId": "foreign"} if spoof else {})))

    def test_independent_business_questions_require_display_and_exact_protocol_answer(self):
        fixture = self.fixture()
        additional = dict(name="publish", reason="separate external change", decision_scope="publish to remote",
                          options=["publish", "wait"], evidence=["current local result"], resume_condition="publish")
        for host in ("codex", "claude"):
            for extra in (dict(solution_decisions=[dict(id="offline", content="显示缓存")]),
                          dict(commands=["git -C . push"], additional_business_confirmation=additional)):
                with self.subTest(host=host, extra=extra):
                    fixture.session(host)
                    fixture.turn("讨论这个结果")
                    spec = dict(fixture.task, **extra)
                    proposal = fixture.change("propose", task=spec)
                    self.assertEqual("needs_inception", proposal["authorization"])
                    with self.assertRaises(TaskGraphError):
                        fixture.change("authorize", id="task-a")
                    fixture.turn("不同意")
                    with self.assertRaises(TaskGraphError):
                        fixture.change("authorize", id="task-a")
                    proposal = fixture.change("propose", task=spec)
                    confirmation = proposal["independent_confirmation"]
                    self.show_question(fixture, confirmation["prompt"], spoof=True)
                    fixture.turn(confirmation["reply"])
                    with self.assertRaises(TaskGraphError):
                        fixture.change("authorize", id="task-a")
                    self.assertFalse(fixture.state()["consumed"])
                    proposal = fixture.change("propose", task=spec)
                    confirmation = proposal["independent_confirmation"]
                    self.show_question(fixture, confirmation["prompt"])
                    other_reply = confirmation["reply"][:-1] + ("0" if confirmation["reply"][-1] != "0" else "1")
                    fixture.turn(other_reply)
                    with self.assertRaises(TaskGraphError):
                        fixture.change("authorize", id="task-a")
                    self.assertFalse(fixture.state()["consumed"])
                    proposal = fixture.change("propose", task=spec)
                    confirmation = proposal["independent_confirmation"]
                    self.show_question(fixture, confirmation["prompt"])
                    fixture.turn(confirmation["reply"])
                    self.assertEqual("queued", fixture.change("authorize", id="task-a")["status"])
                    state = fixture.state()
                    event = state["tasks"]["task-a"]["approval"]["event"]
                    self.assertEqual("independent", event["decision_context"]["kind"])
                    self.assertEqual(proposal["digest"], event["decision_context"]["scope"])
                    self.assertEqual(confirmation, event["decision_context"]["confirmation"])
                    self.assertEqual(fixture.pm, event["actor"])
                    self.assertEqual([event["current"]], state["consumed"])
                    session_inception.verify(fixture.root, fixture.pm, state["tasks"]["task-a"]["approval"]["scope"],
                                             state["tasks"]["task-a"]["approval"])
            fixture.session(host)
            fixture.turn("谢谢")
            proposal = fixture.change("propose", task=dict(fixture.task, commands=["git -C . push"]))
            self.assertEqual("needs_inception", proposal["authorization"])
            confirmation = proposal["independent_confirmation"]
            self.show_question(fixture, confirmation["prompt"])
            fixture.turn(confirmation["reply"])
            with self.assertRaisesRegex(TaskGraphError, "high-impact"):
                fixture.change("authorize", id="task-a")
            self.assertFalse(fixture.state()["consumed"])

    def test_material_natural_decision_binds_original_pm_event_scope_and_control(self):
        fixture = self.fixture()
        spec = dict(fixture.task, solution_decisions=[dict(id="offline", content="显示缓存")])
        for host in ("codex", "claude"):
            fixture.session(host)
            fixture.turn("讨论缓存方案")
            proposal = fixture.change("propose", task=spec)
            self.assertEqual("needs_inception", proposal["authorization"])
            text = "页面继续展示上次同步的数据，就这么定了。"
            # 助手文本不能冒充本轮用户原件，也不能通过 CLI 自述补齐授权。
            self.show_question(fixture, text)
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a")
            fixture.turn(text)
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a", input=text)
            variable = "CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID"
            with patch.dict(os.environ, {variable: "00000000-0000-4000-8000-000000000000"}):
                with self.assertRaisesRegex(ValueError, "PM identity differs from the native session"):
                    fixture.change("authorize", id="task-a")
            self.assertFalse(fixture.state()["consumed"])
            fixture.change("authorize", id="task-a")
            saved = fixture.state()
            approval = saved["tasks"]["task-a"]["approval"]
            event = approval["event"]
            self.assertEqual(dict(kind="pm_interpretation", anchor=proposal["anchor"],
                                  scope=proposal["digest"], action="authorize"), event["decision_context"])
            self.assertEqual(fixture.pm, event["actor"])
            self.assertEqual(text, event["input"])
            self.assertEqual([approval["key"]], saved["consumed"])
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a")
            with self.assertRaises(TaskGraphError):
                session_inception.verify(fixture.root, fixture.pm, dict(approval["scope"], solution_decisions=[]), approval)
            # 原 PM 已登记的撤回按实际动作生效，和是否包含特定撤回词无关。
            fixture.turn("这一项先收掉。")
            fixture.change("cancel", id="task-a")
            saved = fixture.state()
            with self.assertRaisesRegex(TaskGraphError, "withdrawn"):
                session_inception.verify_current_decision(fixture.root, fixture.pm, saved["tasks"]["task-a"],
                    saved["tasks"], controls=saved["decision_controls"])

    def test_independent_claude_native_selection_matches_full_question(self):
        fixture = self.fixture()
        for changed in (True, False):
            fixture.session("claude")
            fixture.turn("讨论方案")
            spec = dict(fixture.task, solution_decisions=[dict(id="offline", content="缓存结果")])
            proposal = fixture.change("propose", task=spec)
            question = deepcopy(proposal["native_question"])
            if changed:
                question["question"] = "unrelated question"
            owner = fixture.pm.split(":")[1]
            meta = dict(sessionId=owner, cwd=str(fixture.root), isSidechain=False, entrypoint="cli", userType="external")
            selected = question["options"][0]["label"]
            fixture.append_claude(dict(meta, type="assistant", uuid="ask", message=dict(role="assistant", content=[
                dict(type="tool_use", id="toolu_question", name="AskUserQuestion", input=dict(questions=[question]))])),
                dict(meta, type="user", uuid="answer", parentUuid="ask", sourceToolAssistantUUID="ask",
                     message=dict(role="user", content=[dict(type="tool_result", tool_use_id="toolu_question", content=selected)]),
                     toolUseResult=dict(answers={question["question"]: selected})))
            if changed:
                with self.assertRaises(TaskGraphError):
                    fixture.change("authorize", id="task-a")
                self.assertFalse(fixture.state()["consumed"])
            else:
                self.assertEqual("queued", fixture.change("authorize", id="task-a")["status"])
                approval = fixture.state()["tasks"]["task-a"]["approval"]
                self.assertEqual(question, approval["event"]["question_original"])
                session_inception.verify(fixture.root, fixture.pm, approval["scope"], approval)

    def test_cancelled_unchanged_revision_requires_fresh_independent_decision(self):
        fixture = self.fixture()
        for host in ("codex", "claude"):
            fixture.session(host)
            fixture.turn("请实现星河看板")
            fixture.change("propose", task=fixture.task)
            fixture.change("authorize", id="task-a")
            old = fixture.state()["tasks"]["task-a"]["approval"]
            fixture.turn("撤回星河看板的授权")
            fixture.change("cancel", id="task-a")
            fixture.turn("谢谢")
            proposal = fixture.change("propose", task=dict(fixture.task, revision=2))
            self.assertEqual("needs_inception", proposal["authorization"])
            self.assertTrue(proposal["cancelled_revision"])
            with self.assertRaises(TaskGraphError):
                fixture.change("authorize", id="task-a")
            confirmation = proposal["independent_confirmation"]
            self.show_question(fixture, confirmation["prompt"])
            fixture.turn(confirmation["reply"])
            fixture.change("authorize", id="task-a")
            state = fixture.state()
            self.assertEqual(old, state["history"][-1]["approval"])
            self.assertEqual(old["decision"]["scope_sha256"], state["tasks"]["task-a"]["approval"]["decision"]["scope_sha256"])
            self.assertNotEqual(old["key"], state["tasks"]["task-a"]["approval"]["key"])

    def test_paraphrased_goal_and_short_linked_reply_are_not_keyword_gated(self):
        fixture = self.fixture()
        for host in ("codex", "claude"):
            fixture.session(host)
            fixture.turn("日常指标太分散了，把汇总结果放到管理台首页吧。")
            proposal = fixture.change("propose", task=fixture.task)
            self.assertEqual("direct", proposal["authorization"])
            fixture.change("authorize", id="task-a")
            fixture.turn("讨论后续列表需求")
            fixture.change("propose", task=fixture.other)
            fixture.turn("就这么定了")
            fixture.change("authorize", id="task-b")
            saved = fixture.state()
            self.assertEqual(2, len(saved["consumed"]))
            self.assertEqual("就这么定了", saved["tasks"]["task-b"]["approval"]["event"]["input"])

    def test_ambiguous_plain_reply_cannot_select_one_of_multiple_pending_proposals(self):
        fixture = self.fixture()
        fixture.turn("讨论管理台需求")
        fixture.change("propose", task=fixture.task)
        fixture.turn("讨论订单需求")
        fixture.change("propose", task=fixture.other)
        fixture.turn("就这么定了")
        with self.assertRaisesRegex(TaskGraphError, "ambiguous pending"):
            fixture.change("authorize", id="task-a")
        self.assertFalse(fixture.state()["consumed"])
        focused = fixture.change("propose", task=fixture.task)
        self.assertEqual("needs_inception", focused["authorization"])
        with self.assertRaises(TaskGraphError):
            fixture.change("authorize", id="task-a")
        fixture.turn("原样即可")
        fixture.change("authorize", id="task-a")
        self.assertIn("task-b", fixture.state()["proposals"])

    def test_new_direct_commission_is_independent_of_older_pending_questions(self):
        fixture = self.fixture()
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                fixture.session(host)
                fixture.turn("讨论星河看板，先不要开工")
                pending = fixture.change("propose", task=fixture.task)
                self.assertEqual("needs_inception", pending["authorization"])
                text = "订单列表这个独立任务请直接开始开发，星河看板继续讨论。"
                fixture.turn(text)
                direct = fixture.change("propose", task=fixture.other)
                self.assertEqual("direct", direct["authorization"])
                self.assertEqual("queued", fixture.change("authorize", id="task-b")["status"])
                state = fixture.state()
                approval = state["tasks"]["task-b"]["approval"]
                self.assertEqual(text, approval["event"]["input"])
                self.assertEqual(direct["anchor"], approval["event"]["current"])
                self.assertEqual([approval["key"]], state["consumed"])
                self.assertEqual(pending, state["proposals"]["task-a"])
                self.assertNotIn("task-a", state["tasks"])
                with self.assertRaises(TaskGraphError):
                    fixture.change("authorize", id="task-a")

                fixture.session(host)
                fixture.turn("讨论星河看板")
                fixture.change("propose", task=fixture.task)
                fixture.turn("讨论订单列表")
                fixture.change("propose", task=fixture.other)
                fixture.turn("就这么定了")
                for task_id in ("task-a", "task-b"):
                    with self.assertRaisesRegex(TaskGraphError, "ambiguous pending"):
                        fixture.change("authorize", id=task_id)
                self.assertFalse(fixture.state()["consumed"])
                self.assertFalse(fixture.state()["tasks"])

    def test_legacy_approval_retains_original_and_scoped_withdrawal(self):
        fixture = self.fixture()
        fixture.turn("请实现星河看板、订单列表")
        proposal = fixture.change("propose", tasks=[fixture.task, fixture.other])
        fixture.change("authorize", ids=proposal["ids"])
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            for task in state["tasks"].values():
                task["approval"].pop("decision")  # original pre-seal approval format
            save()
        saved = fixture.state()
        original = deepcopy(saved["tasks"]["task-b"]["approval"])
        fixture.turn("撤回星河看板的授权")
        fixture.change("cancel", id="task-a")
        restored = fixture.state()
        self.assertEqual(original, restored["tasks"]["task-b"]["approval"])
        session_inception.verify_current_decision(fixture.root, fixture.pm, restored["tasks"]["task-b"],
                                                  restored["tasks"], controls=restored["decision_controls"])
        with self.assertRaisesRegex(TaskGraphError, "withdrawn"):
            session_inception.verify_current_decision(fixture.root, fixture.pm, restored["tasks"]["task-a"],
                                                      restored["tasks"], controls=restored["decision_controls"])

    def test_forged_technical_lineage_cannot_authorize_arbitrary_command(self):
        fixture = self.fixture()
        fixture.turn("请实现星河看板")
        fixture.change("propose", task=fixture.task)
        fixture.change("authorize", id="task-a")
        approval = fixture.state()["tasks"]["task-a"]["approval"]
        altered = dict(approval["scope"], commands=["arbitrary unrelated command"])
        forged = dict(approval, **session_inception._snapshot(fixture.root, fixture.pm, altered),
                      inherited_from=approval["digest"])
        with self.assertRaisesRegex(TaskGraphError, "technical execution lineage"):
            session_inception.verify(fixture.root, fixture.pm, altered, forged)

    def test_old_pending_proposal_and_native_question_scope_binding(self):
        fixture = self.fixture()
        fixture.session("claude")
        fixture.turn("讨论星河看板")
        proposal = fixture.change("propose", task=fixture.task)
        from lib.skills.confirmation_questions import question_for
        plan = session_inception._plan(proposal["scope"], proposal)
        changed = dict(proposal, digest="different")
        self.assertNotEqual(question_for(plan, proposal), question_for(plan, changed))
        # An original 0.4.50 plan lacks the scope-bound native-question revision.
        legacy = dict(proposal)
        legacy.pop("question_version")
        legacy["native_question"] = question_for(plan, legacy)
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            state["proposals"][fixture.task["id"]] = legacy
            save()
        fixture.turn("就这么办")
        fixture.change("authorize", id="task-a")
        self.assertEqual(proposal["digest"], fixture.state()["tasks"]["task-a"]["approval"]["digest"])

    def test_pm_input_reparse_uses_only_one_stable_native_snapshot(self):
        fixture = self.fixture()
        fixture.turn("讨论星河看板")
        fixture.change("propose", task=fixture.task)
        fixture.turn("好的，按这个范围执行")
        with patch.object(pm_inputs, "_input_segment", wraps=pm_inputs._input_segment) as reads:
            retry = fixture.change("propose", task=fixture.task)
            self.assertEqual("confirmed", retry["authorization"])
            self.assertEqual(1, reads.call_count)
            fixture.change("authorize", id="task-a")
            self.assertEqual(2, reads.call_count)
        print("state451 PM proposal retry: one native segment parse; separate authorization reparsed once")


class ReadAndEntryTest(unittest.TestCase):
    def test_material_scope_reuses_exact_bytes_and_rejects_changed_nodes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original = root / "SKILL.md"
            original.write_text("complete material")
            with patch.object(safe_text, "read_file", wraps=safe_text.read_file) as reads:
                with safe_text.material_read_scope():
                    self.assertEqual(b"complete material", safe_text.read_material(original))
                    self.assertEqual(b"complete material", safe_text.read_material(original))
                    self.assertEqual(1, reads.call_count)
                    original.write_text("changed material")
                    with self.assertRaisesRegex(ValueError, "changed"):
                        safe_text.read_material(original)
                with safe_text.material_read_scope():
                    self.assertEqual(b"changed material", safe_text.read_material(original))
                self.assertEqual(2, reads.call_count)
        print("state451 material original read count: 1 within verification, 2 after new verification")

    def test_material_cache_does_not_cross_scope_or_hide_new_optional_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original = root / "missing" / "SKILL.md"
            with safe_text.material_read_scope():
                self.assertIsNone(safe_text.read_material(original))
                original.parent.mkdir()
                original.write_text("new material")
                with self.assertRaisesRegex(ValueError, "changed"):
                    safe_text.read_material(original)
            with safe_text.material_read_scope():
                self.assertEqual(b"new material", safe_text.read_material(original))

    def test_codex_legacy_delivery_automatic_manual_qa_and_archived_stop(self):
        fixture = flow_fixture.LargeSessionPlanTest()
        try:
            fixture.test_delivery_crosses_legacy_limit_and_remains_reviewable()
        finally:
            fixture.doCleanups()

    def test_claude_actual_cli_hook_and_independent_native_qa(self):
        fixture = native_fixture.NativeSessionTest()
        fixture.setUp()
        try:
            fixture.test_claude_shared_named_hook_worker_and_independent_qa()
        finally:
            fixture.doCleanups()
