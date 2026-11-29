"""Run both task pool displays from the actual three packaged helper entry points."""

import hashlib
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from lib import task_pool
from tests import test_plugin_task_pool as guard_fixture
from tests.test_dispatch_admission import plugin_helper
from tests.test_plugin_delivery import PACK, builder, isolated_environment
from tests.test_task_graph_init import ADAPTER
from tests.test_task_graph_records import graph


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
        temporary = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.project = self.workspace / "project"
        self.project.mkdir()
        (self.project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        self.state = self.workspace / "pool"
        self.state.mkdir(mode=0o700)
        self.env = dict(isolated_environment(self.workspace), TMPDIR=str(self.workspace),
                        AWF_TASK_POOL_STATE_HOME=str(self.state))
        self.uuids = {host: uuid4() for host in self.packages}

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

    def test_packaged_observations_keep_legacy_bytes_and_show_changes(self):
        for host in self.packages:
            with self.subTest(host=host):
                existing_state = set(self.state.rglob("*"))
                full = self.pool(host, "view", *CAPACITY)
                self.assertEqual(existing_state, set(self.state.rglob("*")))
                self.assertEqual([], json.loads(full)["tasks"])
                request = f"{host}-observation"
                scratch = self.scratch(host, request)
                self.assertEqual([], list(scratch.iterdir()))
                unregistered_path = scratch / "unregistered.json"
                refused = self.pool(host, "view", "--display", "concise", "--request-id", request,
                                    "--receipt", unregistered_path, code=2)
                self.assertIn("registered", json.loads(refused)["error"])
                self.assertFalse(unregistered_path.exists())
                self.assertEqual(existing_state, set(self.state.rglob("*")))
                self._write_register(host, self.project / f"{request}.json", request)
                registered_full = self.pool(host, "view", *CAPACITY)

                first_path = scratch / "first.json"
                first = self.compact(host, request, first_path, *CAPACITY)
                self._assert_receipt(first, first_path, registered_full)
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
        new_state = self.workspace / "different-project-state"
        new_state.mkdir(mode=0o700)
        self.env["AWF_TASK_POOL_STATE_HOME"] = str(new_state)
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

        # The exact same authoritative file can be registered in another PM pool.
        # Its request scratch no longer has an unambiguous owner.
        self.pool(host, "register", "--record", original_a,
                  "--expect-sha256", hashlib.sha256(original_a.read_bytes()).hexdigest(), pm_id=other_pm)
        ambiguous = scratch_a / "ambiguous.json"
        failure = self.pool(host, "view", "--display", "concise", "--request-id", request_a,
                            "--receipt", ambiguous, code=2)
        self.assertIn("ownership", json.loads(failure)["error"])
        self.assertFalse(ambiguous.exists())

    def test_missing_legacy_original_cannot_be_replaced_by_a_receipt(self):
        host = "codex"
        request = "legacy-request"
        scratch = self.scratch(host, request)
        original = scratch / "original.json"
        self._write_original(original, request)
        key = hashlib.sha256(f"{host}:{self.uuids[host]}".encode()).hexdigest()
        legacy = scratch.parent / "task-pools"
        index = legacy / key / "index.json"
        legacy.mkdir(mode=0o700)
        index.parent.mkdir(mode=0o700)
        with mock.patch.object(tempfile, "tempdir", str(self.workspace)):
            binding = task_pool._snapshot(self.project, str(original)).binding
            task_pool._save(index, {**task_pool._index_scope(self.project, key),
                                    "records": {str(original): {**binding, "title": None}}})
        index_body = index.read_bytes()
        original.unlink()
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
        self.assertEqual([], list(self.state.iterdir()))

    def test_replacement_build_at_same_plugin_path_and_version_refreshes_observation(self):
        host = "codex"
        request = "same-version-replacement"
        scratch = self.scratch(host, request)
        self._write_register(host, self.project / "original.json", request)
        before_path = scratch / "before.json"
        before = self.compact(host, request, before_path)

        plugin = self.packages[host]
        source = self.workspace / "replacement-source"
        shutil.copytree(PACK, source, ignore=shutil.ignore_patterns(".git", "__pycache__"))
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

    def test_native_write_guards_allow_only_scoped_compact_receipts(self):
        fixture = guard_fixture.PackagedTaskPoolTest()
        fixture.plugins, fixture.project = self.packages, self.project
        fixture.workspace, fixture.env = self.workspace, self.env
        outside = self.workspace / "outside.json"
        for host in ("codex", "antigravity"):
            with self.subTest(host=host):
                plugin = self.packages[host]
                request = f"{host}-guard"
                receipt = self.scratch(host, request) / "view.json"
                if host == "codex":
                    pm_id = "codex:main-session"
                    transcript = fixture.codex_rollout("main-session")
                else:
                    pm_id = f"antigravity:{self.uuids[host]}"
                    transcript = fixture.agy_log(str(self.uuids[host]), {
                        "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                    })
                self._write_register(host, self.project / f"{request}.json", request, pm_id=pm_id)
                prefix = ["bash", str(plugin / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                          str(plugin / "plugins/source_pack.py"), "helper", "--project", str(self.project),
                          POOL, "status", "--root", str(self.project), "--pm-id", pm_id,
                          "--display", "concise", "--request-id", request,
                          "--known-fingerprint", "0" * 64, "--receipt"]
                for path, decision in ((receipt, "allow"), (outside, "deny")):
                    command = shlex.join([*prefix, str(path)])
                    if host == "codex":
                        actual = fixture.codex_hook(transcript, "Bash", command)
                    else:
                        actual = fixture.hook_decision(transcript, "run_command",
                                                       {"CommandLine": command, "Cwd": str(self.project)})
                    self.assertEqual(decision, actual)
                result = self.compact(host, request, receipt, "--known-fingerprint", "0" * 64,
                                      pm_id=pm_id, action="status")
                self.assertEqual("observed", result["status"])
                self.assertTrue(receipt.is_file())
        self.assertFalse(outside.exists())
