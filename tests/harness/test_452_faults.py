"""Targeted 0.4.52 regressions, with optional isolated replay of original receipts.

The real replay consumes only the supplied operations evidence, the explicitly
referenced package material and the corresponding native parent/child records.
No original plan, runtime configuration, guard or business file is modified.
"""
from argparse import ArgumentParser
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import private_storage, session_flow, session_native, session_roles, write_guard
from lib.hosts import host_events, native_generation, native_processes, native_tools
from lib.hosts.role_definitions import _codex_definition, _check_overrides
from lib.runtime import record_io as records
from lib.runtime.contracts import TaskGraphError
from tests.harness.dispatch import test_shared_workspace, test_session_native

EVIDENCE = None


def outputs(name):
    rows = []
    for line in (EVIDENCE / (name + ".jsonl")).read_text().splitlines():
        item = json.loads(line).get("item", {})
        raw = item.get("aggregated_output", "")
        if raw.startswith("{"):
            try:
                rows.append((item, json.loads(raw, strict=False)))
            except json.JSONDecodeError:
                continue
    return rows


def sections(reference):
    manifest = json.loads(Path(reference["path"]).read_bytes())
    return {section["field"]: json.loads("".join(Path(page["path"]).read_text().replace("\n", "")
                                                for page in section["pages"]))
            for section in manifest["sections"]}


def legacy_shared_review_runs(root, pm, tasks, task):
    """The d374229 producer's automatic-only inline index."""
    from lib.harness.dispatch import session_auto_evidence
    from lib.harness.task_graph.model import require
    if task.get("reverify"):
        return []
    joint = task.get("members")
    kinds = [("delivery", "writer"), ("review", "reviewer")] if joint else [("delivery", "writer")]
    result = []
    for source in session_flow._review_sources(tasks, task):
        for key, kind in kinds:
            for run in source[key]["runs"]:
                path = Path(run["path"])
                if not path.is_absolute():
                    continue
                require(path.parent.parent == session_auto_evidence._base(root, pm)
                        and records.digest(session_auto_evidence.read(root, path)) == run["sha256"],
                        "invalid shared review source")
                result.append(dict(task_id=source["id"], kind=kind, command=run["command"],
                                   agent_id=run["agent_id"], path=run["path"], sha256=run["sha256"],
                                   exit_code=run["exit_code"]))
    return result


@contextmanager
def historical_inline_producer():
    # 在真实绑定生成前恢复原能力字段和原索引形状，验收阶段使用当前生产实现。
    original_bundle = session_roles.bound_activation_bundle

    def legacy_bundle(binding, **kwargs):
        binding.pop("review_originals_contract", None)
        if not binding.get("shared_review_files"):
            binding.pop("shared_review_files", None)
        return original_bundle(binding, **kwargs)

    with patch.object(session_flow, "_shared_review_runs", legacy_shared_review_runs), \
            patch.object(session_roles, "bound_activation_bundle", legacy_bundle):
        yield


class HandoffFaultTest(unittest.TestCase):
    def original_call_id(self, path):
        call, result = (json.loads(line)["payload"] for line in path.read_bytes().splitlines())
        self.assertTrue(native_tools.codex_call_result_matches(call, result))
        return call["call_id"]

    def review_entry(self, root, run, name, kind):
        # The private receipt keeps the invocation ID. The review index references
        # the original by absolute path and digest instead.
        path = root / run["path"]
        row = dict(run, task_id=name, kind=kind, path=str(path))
        self.assertEqual(self.original_call_id(path), row.pop("call_id"))
        return row

    def check_binding_mutations(self, fixture, mutations, *, joint=False, runs=None):
        # Exercise the full PASS transition without committing a broken review.
        action = "integrate" if joint else "review"
        data = dict(id="A", verdict="PASS", **(dict(runs=runs) if runs is not None else dict(auto_evidence=True)))
        if joint:
            data["phase"] = "review"
        for changes in mutations:
            with self.subTest(fields=list(changes)), session_flow._plan(
                    fixture.root, fixture.pm, write=False) as (state, save):
                job = state["tasks"]["A"]
                if joint:
                    job = job["integration"]
                binding = job["binding"]
                for name, value in changes.items():
                    if value is None:
                        binding.pop(name)
                    else:
                        binding[name] = value
                with self.assertRaises(TaskGraphError):
                    session_flow._transition(fixture.root, fixture.pm, state, action, data, save)

    def test_isolated_large_review_packet_native_reads_and_formal_acceptance(self):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.spec["paths"].append("bulk")
        bulk = fixture.root / "bulk"
        bulk.mkdir()
        # 真实目录前后快照构成超限的交付，避免通过伪造计划或替换正式验收函数来测试。
        for index in range(2200):
            (bulk / (f"{index:04d}-" + "component-" * 17 + ".txt")).write_text("baseline")
        fixture.start_worker()
        (fixture.workspace / "board").write_text("board")
        writer_runs = fixture.finish("DELIVERED")
        self.assertEqual("awaiting_qa", fixture.cli("deliver", runs=writer_runs)["status"])
        bound = fixture.launch("reviewer", contract=True, compact_review=True, codex_resume=True,
                               native_fields=["agent_type", "fork_turns", "task_name"])
        self.addCleanup(shutil.rmtree, fixture.workspace.parent.parent)
        reference = bound["instructions"]["review_handoff"]
        folder = fixture.workspace.parent
        self.assertEqual(folder, Path(reference["path"]).parent)
        self.assertFalse(folder.is_relative_to(session_flow.location(fixture.root, fixture.pm)))
        self.assertNotIn("review_packet", bound["instructions"])
        self.assertNotIn("repositories", bound)
        with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
            _, packet = session_flow._review_packet(fixture.root, task, task["binding"])
            expected = session_flow._isolated_review_sections(fixture.root, task, packet)
        old_body = private_storage.json_body(packet)
        self.assertGreater(len(old_body), 1_000_000)
        self.assertEqual(expected, sections(reference))
        files = private_storage.review_handoff_files(folder, fixture.marker, reference,
                    required_fields=private_storage.REVIEW_PACKET_FIELDS, expected_sections=expected)
        self.assertTrue(all(Path(path).stat().st_mode & 0o077 == 0 for path in files))
        self.assertLess(Path(bound["instructions"]["activation_file"]).stat().st_size, 45_000)
        self.assertLess(max(Path(path).stat().st_size for path in files), private_storage.MAX_CODEX_HANDOFF_BYTES)
        self.assertLess(len(json.dumps(bound, ensure_ascii=False).encode()), private_storage.MAX_CODEX_HANDOFF_BYTES)
        mandatory = private_storage.review_handoff_files(folder, fixture.marker, reference,
                    required_fields=private_storage.REVIEW_PACKET_FIELDS, expected_sections=expected, required_only=True)
        optional = [name for name in files if name not in mandatory and name != reference["path"]]
        self.assertTrue(optional)
        originals = expected["native_transcript_paths"]
        # Reviewers can consult the manifest and original evidence in any order.
        runs = fixture.finish("PASS", extra_reads=[*originals, optional[0], *reversed(mandatory)])
        self.check_binding_mutations(fixture, [
            dict(shared_review_files=None),
            dict(review_handoff=None, review_handoff_packet=None, review_originals_contract=None, shared_review_files=None),
            dict(review_handoff={k: v for k, v in reference.items() if not k.startswith("index_")},
                 review_originals_contract="packet-pages")], runs=runs)
        manifest = Path(reference["path"])
        saved = manifest.read_bytes()
        manifest.write_bytes(saved + b"corrupt")
        with self.assertRaises(TaskGraphError):
            fixture.cli("review", verdict="PASS", runs=runs)
        manifest.write_bytes(saved)
        page = Path(optional[-1])
        self.assertNotEqual(optional[0], optional[-1])
        body = page.read_bytes()
        page.unlink()
        with self.assertRaisesRegex(TaskGraphError, "missing or changed review handoff page"):
            fixture.cli("review", verdict="PASS", runs=runs)
        page.write_bytes(body + b"corrupt")
        page.chmod(0o600)
        with self.assertRaisesRegex(TaskGraphError, "missing or changed review handoff page"):
            fixture.cli("review", verdict="PASS", runs=runs)
        page.write_bytes(body)
        transcript = Path(originals[0])
        retained = transcript.with_suffix(".retained")
        transcript.rename(retained)
        with self.assertRaises(TaskGraphError):
            fixture.cli("review", verdict="PASS", runs=runs)
        retained.rename(transcript)
        self.assertEqual("reviewing", fixture.cli("view")["tasks"][0]["status"])
        self.assertEqual("accepted", fixture.cli("review", verdict="PASS", runs=runs)["status"])
        sizes = [Path(path).stat().st_size for path in files]
        print(f"isolated formal review: old packet {len(old_body)} B; core {Path(bound['instructions']['activation_file']).stat().st_size} B; "
              f"{len(files)} evidence files / {sum(sizes)} B / max {max(sizes)} B; complete native reads, original receipt and acceptance")

    def isolated_legacy_small_packet(self, contract):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        original_bundle = session_roles.bound_activation_bundle
        original_cli = fixture.cli

        def legacy_bundle(binding, **kwargs):
            if "review_packet_sha256" in binding:
                binding.pop("shared_review_files", None)
                if contract is None:
                    binding.pop("review_originals_contract", None)
                else:
                    binding["review_originals_contract"] = contract
            return original_bundle(binding, **kwargs)

        def historical_cli(action, **kwargs):
            if action == "bind":
                with patch.object(session_roles, "bound_activation_bundle", legacy_bundle):
                    reply = original_cli(action, **kwargs)
                if "review_packet" in reply["instructions"]:
                    with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
                        binding = state["tasks"]["A"]["binding"]
                    self.assertNotIn("shared_review_files", binding)
                    self.assertEqual(contract, binding.get("review_originals_contract"))
                    self.assertNotIn("packet-originals", Path(reply["instructions"]["activation_file"]).read_text())
                return reply
            return original_cli(action, **kwargs)

        fixture.cli = historical_cli
        # 旧生成时的精确形状和激活先冻结，当前正式验收不要求历史未绑定的原件首读，仍拒绝缺失回执。
        fixture.check_review_packet_original(read_original=False)

    def test_isolated_legacy_small_packet_compatibility(self):
        self.isolated_legacy_small_packet(None)

    def test_isolated_digest_small_packet_compatibility(self):
        self.isolated_legacy_small_packet("packet")

    def test_isolated_small_packet_frozen_digest_cannot_be_deleted(self):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.start_worker()
        (fixture.workspace / "board").write_text("board")
        originals = fixture.finish("DELIVERED")
        fixture.cli("deliver", runs=originals)
        bound = fixture.launch("reviewer", contract=True, compact_review=True, codex_resume=True,
                               native_fields=["agent_type", "fork_turns", "task_name"])
        self.addCleanup(shutil.rmtree, fixture.workspace.parent.parent)
        packet = Path(bound["instructions"]["review_packet"])
        body = packet.read_bytes()
        runs = fixture.finish("PASS", extra_reads=[str(fixture.root / originals[0]["path"])])
        with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            original = state["tasks"]["A"]["binding"]
        self.assertEqual("packet-originals", original["review_originals_contract"])
        self.check_binding_mutations(fixture, [
            dict(review_packet_sha256=None), dict(shared_review_files=None),
            dict(review_originals_contract=None, shared_review_files=None),
            dict(review_originals_contract=None, review_packet_sha256=None, shared_review_files=None),
            dict(shared_review_files=None, review_originals_contract="packet")], runs=runs)
        packet.write_bytes(body + b"corrupt")
        with self.assertRaisesRegex(TaskGraphError, "review packet changed"):
            fixture.cli("review", verdict="PASS", runs=runs)
        packet.write_bytes(body)
        self.assertEqual("accepted", fixture.cli("review", verdict="PASS", runs=runs)["status"])

    def test_isolated_small_packet_requires_all_mixed_originals(self):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        commands = ["cat board", "cat -- board"]
        fixture.spec["commands"] = commands
        fixture.start_worker()
        (fixture.workspace / "board").write_text("board")
        manual = fixture.finish("DELIVERED", commands=commands)
        with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            writer_binding = state["tasks"]["A"]["binding"]
        automatic = dict(auto_evidence=True)
        session_native.observe(fixture.root, fixture.pm, writer_binding, "DELIVERED", automatic,
                               approved_commands=commands)
        mixed = [manual[0], automatic["runs"][1]]
        self.assertEqual("awaiting_qa", fixture.cli("deliver", runs=mixed)["status"])
        # 非精简回复也使用相同的新小包契约；读取原件仍指向原工程和原 PM，而不是隔离副本。
        bound = fixture.launch("reviewer", contract=True, codex_resume=True,
                               native_fields=["agent_type", "fork_turns", "task_name"])
        self.addCleanup(shutil.rmtree, fixture.workspace.parent.parent)
        packet = Path(bound["instructions"]["review_packet"])
        paths = [str(fixture.root / run["path"]) for run in mixed]
        self.assertFalse(Path(mixed[0]["path"]).is_absolute())
        self.assertTrue(Path(mixed[1]["path"]).is_absolute())
        self.assertEqual(paths, json.loads(packet.read_bytes())["native_transcript_paths"])
        expected = [dict(run, call_id=self.original_call_id(Path(path))) for run, path in zip(mixed, paths, strict=True)]
        self.assertEqual(expected, json.loads(packet.read_bytes())["delivery"]["runs"])
        with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            binding = state["tasks"]["A"]["binding"]
        self.assertEqual("packet-originals", binding["review_originals_contract"])
        self.assertEqual(dict(zip(paths, (run["sha256"] for run in mixed), strict=True)), binding["shared_review_files"])
        runs = fixture.finish("PASS", commands=commands, extra_reads=list(reversed(paths)))
        for missing in (packet, *map(Path, paths)):
            retained = missing.with_suffix(".retained")
            missing.rename(retained)
            try:
                with self.subTest(missing=missing), self.assertRaises(TaskGraphError):
                    fixture.cli("review", verdict="PASS", runs=runs)
            finally:
                retained.rename(missing)
        for path in map(Path, paths):
            original = path.read_bytes()
            path.write_bytes(original + b"corrupt")
            try:
                with self.assertRaises(TaskGraphError):
                    fixture.cli("review", verdict="PASS", runs=runs)
            finally:
                path.write_bytes(original)
        self.assertEqual("reviewing", fixture.cli("view")["tasks"][0]["status"])
        self.assertEqual("accepted", fixture.cli("review", verdict="PASS", runs=runs)["status"])
        print("isolated small packet: noncompact mixed manual/automatic receipts; missing packet and each missing or tampered original rejected; recovered PASS")

    def isolated_joint_review(self, automatic, *, inline_contract=None):
        from tests.harness.dispatch.session_fixtures import pm_decision, user_turn
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        expected = []
        for name, spec in [("A", fixture.spec), ("B", dict(fixture.spec, id="B", request_id="A",
                            goal="订单列表", paths=["orders"], inputs=["board"]))]:
            if name == "B":
                user_turn(fixture.home, fixture.root, fixture.pm, "请实现订单列表")
            proposal = fixture.cli("propose", task=spec)
            fixture.cli("authorize", id=name, decision=pm_decision(proposal))
            fixture.launch("writer" + name, task_id=name)
            (fixture.workspace / spec["paths"][0]).write_text("board")
            runs = fixture.finish("DELIVERED")
            fixture.cli("deliver", id=name, **(dict(auto_evidence=True) if (name, "writer") in automatic else dict(runs=runs)))
            fixture.launch("qa" + name, task_id=name)
            runs = fixture.finish("PASS")
            fixture.cli("review", id=name, verdict="PASS",
                        **(dict(auto_evidence=True) if (name, "reviewer") in automatic else dict(runs=runs)))
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            if inline_contract is None:
                state["tasks"]["A"]["prior_review_finding"] = "历史联合审查内容。" * 8000
            for name in ("A", "B"):
                for field, kind in (("delivery", "writer"), ("review", "reviewer")):
                    run, = state["tasks"][name][field]["runs"]
                    self.assertEqual((name, kind) in automatic, Path(run["path"]).is_absolute())
                    expected.append(self.review_entry(fixture.root, run, name, kind))
            save()
        def bind_joint():
            return fixture.launch("joint", joint=True, contract=True, compact_review=True, codex_resume=True,
                                  native_fields=["agent_type", "fork_turns", "task_name"])

        if inline_contract == "historical":
            # 旧隔离联合正文只包含 joint_baseline，未单独下发共享原件索引。
            with historical_inline_producer(), patch.object(session_flow, "_shared_review_runs", return_value=[]):
                bound = bind_joint()
        else:
            bound = bind_joint()
        self.addCleanup(shutil.rmtree, fixture.workspace.parent.parent)
        if inline_contract is not None:
            self.assertNotIn("review_handoff", bound["instructions"])
            self.assertNotIn("review_packet", bound["instructions"])
            self.assertIn("joint_baseline", bound["instructions"])
            originals = [row["path"] for row in expected]
            historical = inline_contract == "historical"
            self.assertEqual([] if historical else expected, bound["instructions"].get("review_runs", []))
            report = dict(covered_audit_surfaces=["standards-conformance", "integration"])
            fixture.finish("PASS", report=report, extra_reads=[] if historical else originals)
            with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
                frozen = state["tasks"]["A"]["integration"]["binding"]
            self.assertEqual(None if historical else "inline", frozen.get("review_originals_contract"))
            if historical:
                self.assertNotIn("shared_review_files", frozen)
            else:
                self.check_binding_mutations(fixture, [
                    dict(shared_review_files=None),
                    dict(review_originals_contract=None, shared_review_files=None)], joint=True)
            for path in map(Path, originals):
                retained = path.with_suffix(".retained")
                path.rename(retained)
                with self.assertRaises(TaskGraphError):
                    fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
                retained.rename(path)
            self.assertEqual("accepted", fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])
            print(f"isolated joint small inline ({inline_contract}): all manual and automatic originals verified; recovered PASS")
            return
        reference = bound["instructions"]["review_handoff"]
        self.assertEqual(fixture.workspace.parent, Path(reference["path"]).parent)
        self.assertNotIn("joint_baseline", bound["instructions"])
        data = sections(reference)
        self.assertEqual(data["joint_baseline"]["member_changes_section"], "review_changes")
        self.assertEqual(["A", "B"], [item["task_id"] for item in data["review_changes"]])
        self.assertEqual(expected, data["review_runs"])
        files = private_storage.review_handoff_files(fixture.workspace.parent, fixture.marker, reference)
        originals = [run["path"] for run in expected]
        report = dict(covered_audit_surfaces=["standards-conformance", "integration"])
        fixture.finish("PASS", report=report, extra_reads=[*originals, *files])
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            binding = state["tasks"]["A"]["integration"]["binding"]
            index = dict(binding["shared_review_files"])
            self.assertEqual({run["path"]: run["sha256"] for run in expected}, index)
            del binding["shared_review_files"][originals[-1]]
            save()
        with self.assertRaisesRegex(TaskGraphError, "bound review original receipts differ"):
            fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            state["tasks"]["A"]["integration"]["binding"]["shared_review_files"] = index
            save()
        with session_flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            tasks = state["tasks"]
            job = tasks["A"]["integration"]
            if automatic:
                with self.assertRaisesRegex(TaskGraphError, "another PM"):
                    session_flow._shared_review_runs(fixture.root, "codex:" + str(uuid4()), tasks, job)
        # 即使索引路径和摘要仍正确、清单所有哈希重新计算，错误成员归属也不能通过正式验收。
        manifest_path = Path(reference["path"])
        manifest_body = manifest_path.read_bytes()
        manifest = json.loads(manifest_body)
        run_section = next(item for item in manifest["sections"] if item["field"] == "review_runs")
        page, = run_section["pages"]
        page_path = Path(page["path"])
        page_body = page_path.read_bytes()
        forged = json.loads(page_body.replace(b"\n", b""))
        forged[0]["task_id"] = "B"
        forged_body = private_storage.plan_objects.body(forged)
        page_path.write_bytes(forged_body)
        page.update(bytes=len(forged_body), sha256=records.digest(forged_body))
        run_section["sha256"] = page["sha256"]
        manifest_path.write_bytes(json.dumps(manifest, ensure_ascii=False, indent=2).encode())
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            state["tasks"]["A"]["integration"]["binding"]["review_handoff"] = dict(reference,
                sha256=records.digest(manifest_path.read_bytes()))
            save()
        with self.assertRaisesRegex(TaskGraphError, "review handoff differs from frozen delivery"):
            fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
        page_path.write_bytes(page_body)
        manifest_path.write_bytes(manifest_body)
        with session_flow._plan(fixture.root, fixture.pm, write=True) as (state, save):
            state["tasks"]["A"]["integration"]["binding"]["review_handoff"] = reference
            save()
        # 所有原件必须仍在，且字节与已绑定回执一致。故障后同次验收可以恢复。
        for original in (Path(originals[0]), Path(originals[-1])):
            saved = original.read_bytes()
            retained = original.with_suffix(".retained")
            original.rename(retained)
            with self.assertRaises(TaskGraphError):
                fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
            retained.rename(original)
            original.write_bytes(saved + b"corrupt")
            with self.assertRaises(TaskGraphError):
                fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
            original.write_bytes(saved)
        self.assertEqual("reviewing", fixture.cli("view")["tasks"][0]["integration"]["status"])
        self.assertEqual("accepted", fixture.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])
        print(f"isolated joint original receipts: {4-len(automatic)} manual, {len(automatic)} automatic; "
              "all four read, omission/missing/tampered and wrongly attributed originals rejected, recovered formal acceptance")

    def test_isolated_joint_review_uses_bounded_member_evidence(self):
        self.isolated_joint_review({(name, kind) for name in ("A", "B") for kind in ("writer", "reviewer")})

    def test_isolated_joint_review_preserves_all_four_historical_manual_originals(self):
        self.isolated_joint_review(set())

    def test_isolated_joint_review_mixed_originals(self):
        self.isolated_joint_review({("A", "writer"), ("B", "reviewer")})

    def test_isolated_joint_historical_inline_originals(self):
        self.isolated_joint_review({("A", "writer"), ("B", "reviewer")}, inline_contract="historical")

    def test_isolated_joint_new_inline_originals(self):
        self.isolated_joint_review({("A", "writer"), ("B", "reviewer")}, inline_contract="complete")

    def test_codex_large_review_requires_every_private_page_and_formal_receipt(self):
        self.check_large_review_pages()

    def check_large_review_pages(self):
        flow = test_shared_workspace.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.contract_writer()
        flow.board.write_text("board")
        flow.runs()
        self.assertEqual("awaiting_qa", flow.cli("deliver", auto_evidence=True)["status"])
        finding = "原件和历史验收。" * 8000
        with session_flow._plan(flow.root, flow.fixture.pm, write=True) as (state, save):
            state["tasks"]["A"]["prior_review_finding"] = finding
            save()
        launch = flow.reserve(contract=True)
        flow.spawn(launch, launch["task_name"])
        bound = flow.bind(compact=True)
        reference = bound["instructions"]["review_handoff"]
        self.assertNotIn("repositories", bound)
        path = Path(reference["path"])
        files = private_storage.review_handoff_files(path.parent, flow.marker, reference)
        data = sections(reference)
        self.assertEqual(data["review_context"][0]["previous_finding_untrusted"], finding)
        self.assertEqual(data["scope"]["commands"], ["cat board"])
        self.assertEqual(len(data["review_runs"]), 1)
        self.assertLess(Path(bound["instructions"]["activation_file"]).stat().st_size, 45_000)
        calls = []
        for name in [*files, *(item["path"] for item in data["review_runs"])]:
            calls.extend(flow.command("cat -- " + shlex.quote(name), Path(name).read_text()))
        terminal = flow.fixture.terminal("PASS", flow.marker)
        flow.turn(terminal, activate=True, calls=calls + flow.command("cat board", "board"))
        self.check_binding_mutations(flow.fixture, [
            dict(shared_review_files=None),
            dict(review_handoff=None, review_originals_contract=None)])
        manifest_body = path.read_bytes()
        path.unlink()
        with self.assertRaises(TaskGraphError):
            flow.cli("review", verdict="PASS", auto_evidence=True)
        self.assertTrue(flow.guard())
        path.write_bytes(manifest_body)
        path.chmod(0o600)
        page = Path(list(files)[1])
        original = page.read_bytes()
        page.write_bytes(original + b"tamper")
        with self.assertRaises(TaskGraphError):
            flow.cli("review", verdict="PASS", auto_evidence=True)
        self.assertTrue(flow.guard())
        page.write_bytes(original)
        self.assertEqual("accepted", flow.cli("review", verdict="PASS", auto_evidence=True)["status"])
        self.assertFalse(flow.guard())

    def test_joint_review_large_context_uses_member_references_and_current_receipts(self):
        flow = test_shared_workspace.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        original_bind, original_runs = flow.bind, flow.runs

        def bind(*args, **kwargs):
            if kwargs.get("joint"):
                with session_flow._plan(flow.root, flow.fixture.pm, write=True) as (state, save):
                    state["tasks"]["A"]["prior_review_finding"] = "历史核查内容。" * 5000
                    save()
            return original_bind(*args, **kwargs)

        def runs(*args, **kwargs):
            reference = flow.bound["instructions"].get("review_handoff")
            if not reference:
                return original_runs(*args, **kwargs)
            files = private_storage.review_handoff_files(Path(reference["path"]).parent, flow.marker, reference)
            data = sections(reference)
            self.assertEqual(data["joint_baseline"]["member_changes_section"], "review_changes")
            self.assertEqual(["A", "B"], [row["repositories_scope_member"] for row in data["review_changes"]])
            self.assertEqual(len(data["review_runs"]), 4)
            calls = []
            for name in [*files, *(item["path"] for item in data["review_runs"])]:
                calls.extend(flow.command("cat -- " + shlex.quote(name), Path(name).read_text()))
            terminal = flow.fixture.terminal("PASS", flow.marker, kwargs.get("report"))
            flow.turn(terminal, activate=True, calls=calls + flow.command("cat board", "board"))
            return []

        flow.bind, flow.runs = bind, runs
        flow.joint_review(automatic=True)
        self.assertEqual("accepted", flow.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])
        self.assertFalse(flow.guard())

    def shared_joint_review_mixed_member_originals(self, *, historical=False):
        from tests.harness.dispatch.session_fixtures import pm_decision, user_turn
        flow = test_shared_workspace.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        fixture = flow.fixture
        for name, path in (("A", "board"), ("B", "orders")):
            spec = dict(fixture.spec, locks=["runner-" + name])
            if name == "B":
                user_turn(fixture.home, fixture.root, fixture.pm, "请实现订单列表")
                spec = dict(spec, id=name, request_id="A", goal="订单列表", paths=[path], inputs=["board"])
            proposal = flow.cli("propose", task=spec)
            flow.cli("authorize", id=name, decision=pm_decision(proposal))
            launch = flow.reserve(name, contract=True)
            flow.spawn(launch, launch["task_name"])
            flow.bind(name)
            (flow.root / path).write_text(path)
            runs = flow.runs()
            writer = dict(runs=runs, release=dict(marker=flow.marker, evidence="Writer host turn ended: " + flow.thread))
            self.assertEqual("awaiting_qa", flow.cli("deliver", id=name,
                             **(writer if name == "A" else dict(auto_evidence=True)))["status"])
            launch = flow.reserve(name, contract=True)
            flow.spawn(launch, launch["task_name"])
            flow.bind(name)
            runs = flow.runs(reviewer=True)
            reviewer = dict(runs=runs, release=dict(marker=flow.marker, evidence="Reviewer host turn ended: " + flow.thread))
            self.assertEqual("accepted", flow.cli("review", id=name, verdict="PASS",
                             **(dict(auto_evidence=True) if name == "A" else reviewer))["status"])
        launch = flow.reserve(joint=True, contract=True)
        flow.spawn(launch, launch["task_name"])
        if historical:
            # d374229 共享内联生成器的原合同：自动绝对路径保留，手工相对路径跳过。
            # 绑定时生成历史交接，正式验收仍走当前生产路径。
            with historical_inline_producer():
                bound = flow.bind(joint=True)
        else:
            bound = flow.bind(joint=True)
        self.assertNotIn("review_handoff", bound["instructions"])
        expected = []
        with session_flow._plan(flow.root, fixture.pm, write=False) as (state, _):
            for name in ("A", "B"):
                for field, kind in (("delivery", "writer"), ("review", "reviewer")):
                    run, = state["tasks"][name][field]["runs"]
                    expected.append(self.review_entry(flow.root, run, name, kind))
        historical_runs = [row for row in expected if not Path(row["path"]).is_relative_to(flow.root)]
        self.assertEqual(historical_runs if historical else expected, bound["instructions"]["review_runs"])
        self.assertEqual(2, sum(Path(row["path"]).is_relative_to(flow.root) for row in expected))
        flow.runs(reviewer=True, report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        with session_flow._plan(flow.root, fixture.pm, write=False) as (state, _):
            binding = state["tasks"]["A"]["integration"]["binding"]
        self.assertEqual(None if historical else "inline", binding.get("review_originals_contract"))
        index = binding["shared_review_files"]
        legacy_index = {row["path"]: row["sha256"] for row in historical_runs}
        self.assertEqual(legacy_index if historical else {row["path"]: row["sha256"] for row in expected}, index)
        if not historical:
            self.check_binding_mutations(fixture, [
                dict(shared_review_files=None), dict(shared_review_files=legacy_index),
                dict(review_originals_contract=None, shared_review_files=legacy_index),
                dict(review_originals_contract=None, shared_review_files=None)], joint=True)
        # 旧自动索引无法代替手工原件；旧绑定的两类原件仍必须真实完整。
        for row in expected:
            original = Path(row["path"])
            backup = original.with_suffix(".retained")
            original.rename(backup)
            with self.assertRaises(TaskGraphError):
                flow.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
            backup.rename(original)
        self.assertEqual("accepted", flow.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])
        self.assertFalse(flow.guard())
        print(f"shared managed inline joint ({'historical automatic-only' if historical else 'frozen complete'}): "
              "mixed manual/automatic original loss rejected; frozen member receipts and recovered PASS")

    def test_shared_joint_review_mixed_member_originals(self):
        self.shared_joint_review_mixed_member_originals()

    def test_shared_joint_legacy_inline_mixed_member_originals(self):
        self.shared_joint_review_mixed_member_originals(historical=True)

    def test_unstarted_fresh_reservation_needs_current_host_release(self):
        flow = test_shared_workspace.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.approve()
        launch = flow.reserve(contract=True)
        self.assertTrue(flow.guard())
        result = flow.recover()
        self.assertFalse(result["ready"])
        self.assertEqual(["inspect_reservation"], [row["next_action"] for row in result["retained"]])
        marker = launch["marker"]
        for release in (None, dict(marker=marker, evidence=" "), dict(marker="stale", evidence="old stop")):
            with self.subTest(release=release), self.assertRaises(TaskGraphError):
                flow.cli("abandon", **(dict(release=release) if release else dict(marker=marker)))
            self.assertTrue(flow.guard())
        release = dict(marker=marker, evidence="Host launch log checked, reservation never launched")
        self.assertEqual("queued", flow.cli("abandon", release=release)["status"])
        self.assertEqual(["A"], flow.recover()["ready"])
        self.assertFalse(flow.guard())
        self.assertFalse(flow.recover().get("next_actions"))

    def test_claude_large_review_enters_formal_acceptance(self):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.claude_workflow("named", shared=True, large_review=True)

    def test_claude_historical_manual_inline_preserves_original_binding(self):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        original_cli = fixture.cli

        def historical_cli(action, **kwargs):
            if action == "bind":
                with historical_inline_producer():
                    return original_cli(action, **kwargs)
            return original_cli(action, **kwargs)

        fixture.cli = historical_cli
        fixture.claude_workflow("named", shared=True, manual=True, legacy_review=True)

    def test_claude_native_inline_complete_index_cannot_be_downgraded(self):
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.claude_workflow("named", shared=True, manual=True, inline_review=True, reject_downgrade=True)


class OriginalFaultReplay(unittest.TestCase):
    def setUp(self):
        if EVIDENCE is None:
            self.skipTest("provide --evidence-dir for original receipt replay")
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="xy452-fault-replay-"))).resolve()
        self.active = outputs("active")
        self.first = next(value for _, value in self.active if value.get("kind") == "writer" and value.get("reuse") is False)
        self.retry = next(value for _, value in self.active if value.get("kind") == "writer" and value.get("reuse") is True)
        self.writer = next(value for _, value in self.active if value.get("marker") == self.first["marker"] and value.get("status") == "writing")
        self.review = next(value for _, value in self.active if value.get("status") == "reviewing" and value.get("instructions", {}).get("activation_file"))
        self.old_package = Path(self.writer["instructions"]["skill_files"][0]).parents[2]
        self.project = Path(self.first["workspace"])
        self.pm = "codex:" + self.first["app_server_turn"]["threadId"]
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.home / "data"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))

    def profile(self):
        # Compact CLI replies intentionally omitted resources. The original five
        # paths are independently pinned by the original 451 physical package.
        metadata = json.loads((self.old_package / "sources.json").read_bytes())
        names = [str(Path(path).relative_to(self.old_package)) for path in self.writer["instructions"]["skill_files"]]
        names.extend(("plugins/plugin-context.md", "roles/" + self.first["profile"]["role"] + ".md",
                      "skills/xy-workflow/references/skill-selection.md"))
        fingerprints = {name: records.digest((self.old_package / name).read_bytes()) for name in names}
        self.assertEqual(fingerprints, {name: metadata["payload_sha256"][name] for name in names})
        profile = dict(self.first["profile"], resources=fingerprints)
        candidate = dict(self.first, profile=profile)
        # The historical launch commitment included the exact prompt of that release.
        with patch.object(native_generation, "prompt", return_value=self.first["prompt"]):
            self.assertEqual(self.first["task_name"], native_generation.codex_task_name(candidate))
        return profile

    def test_real_current_and_historical_roles_no_configuration_writes(self):
        newer = next(value for _, value in outputs("cleanup") if value.get("instructions", {}).get("skill_files"))
        package = Path(newer["instructions"]["skill_files"][0]).parents[2]
        user = self.old_package.parents[4]
        # The Codex host root is the ancestor of plugins/cache, checked from the
        # original explicit package path. Never invent or scan a configuration root.
        self.assertEqual(user / "plugins/cache", self.old_package.parents[2])
        configuration = user / "agents"
        original = {}
        templates = package / "native-agent-templates/codex"
        for template in sorted(templates.glob("xy-*.toml")):
            role = template.stem
            actual = configuration / template.name
            if not actual.is_file():
                continue
            raw = actual.read_bytes()
            original[actual] = records.digest(raw)
            digest, _ = _codex_definition(self.project, role, user, str(template.relative_to(package)), package=package)
            self.assertEqual(digest, original[actual])
        self.assertEqual(len(original), 7)
        isolated = self.home / "host"
        (isolated / "agents").mkdir(parents=True)
        role = "xy-backend"
        template = templates / (role + ".toml")
        relative = str(template.relative_to(package))
        target = isolated / "agents" / template.name
        self.assertIsNone(_codex_definition(self.home, role, isolated, relative, package=package, optional=True))
        target.write_bytes((self.old_package / relative).read_bytes())
        self.assertEqual(records.digest(target.read_bytes()), _codex_definition(self.home, role, isolated, relative, package=package)[0])
        target.write_bytes(template.read_bytes())
        self.assertEqual(records.digest(target.read_bytes()), _codex_definition(self.home, role, isolated, relative, package=package)[0])
        target.write_bytes((configuration / template.name).read_bytes() + b'\nmodel = "manual"\n')
        _, actual = _codex_definition(self.home, role, isolated, relative, package=package)
        with self.assertRaises(TaskGraphError):
            _check_overrides(actual, {"model": "different"})
        target.write_bytes(target.read_bytes().replace(b"Never delegate", b"Delegate freely"))
        with self.assertRaises(TaskGraphError):
            _codex_definition(self.home, role, isolated, relative, package=package, optional=True)
        from native_config import preparation, inventory, preference_contract
        target.write_bytes((configuration / template.name).read_bytes())
        source = preparation.load(package)
        found = inventory.discover("codex", self.home, host_roots={"codex": isolated})
        reports = {row["role"]: row for row in preparation.inspect_definitions(source, found, isolated)}
        self.assertEqual(reports[role]["reason"], "compatible_managed_template")
        target.unlink()
        with (patch.dict(os.environ, CODEX_HOME=str(isolated)),
              patch.dict(sys.modules, {"plugins.dispatch_preferences": preference_contract}),
              patch.object(session_roles, "PACKAGE", package)):
            preference = preference_contract.preference_path("codex")
            preference.parent.mkdir(parents=True)
            preference.write_text(json.dumps(dict(preference_contract.empty_document("codex"),
                                                  agents={role: {"model": "chosen", "effort": "high"}})))
            before = preference.read_bytes()
            profile = session_roles.resolve(self.home, self.pm, {"role": role}, "writer", "named",
                                            allow_unregistered=True)
            self.assertEqual(profile["mode"], "injected")
            self.assertEqual(profile["native_arguments"], {"fork_turns": "none", "model": "chosen", "reasoning_effort": "high"})
            with self.assertRaises(TaskGraphError):
                session_roles.check_options(profile, {"fork_turns", "task_name"}, {"shared_workspace": True})
            self.assertEqual(preference.read_bytes(), before)
        # Verify the historical bytes against their own captured tool result.
        # A current handoff can use the same approved materials with new wording.
        profile = self.profile()
        saved = self.check_captured_activation(self.writer)
        self.assertIn(self.first["marker"], saved)
        self.assertRegex(saved, r"Bound project turn [0-9a-f]+\.")
        with patch.object(session_roles, "PACKAGE", package):
            current, (_, skills) = session_roles.bound_activation_bundle(dict(self.first, profile=profile))
        self.assertIn(self.first["marker"], current)
        self.assertEqual(len(skills), len(self.writer["instructions"]["skill_files"]))
        for old, (new, body) in zip(self.writer["instructions"]["skill_files"], skills, strict=True):
            self.assertIn(old, saved)
            self.assertIn(new, current)
            self.assertEqual(Path(old).relative_to(self.old_package), Path(new).relative_to(package))
            self.assertEqual(Path(old).read_bytes(), body.encode())
        self.assertEqual(original, {path: records.digest(path.read_bytes()) for path in original})
        print(f"actual role definitions: {len(original)} read-only compatible; current, missing, custom and strict override tested")
        native_roles = set()
        for _, bound in outputs("cleanup"):
            if bound.get("status") not in {"writing", "reviewing"}:
                continue
            self.check_captured_activation(bound)
            native_roles.add("reviewer" if bound["status"] == "reviewing" else "writer")
        self.assertEqual(native_roles, {"writer", "reviewer"})

    def check_captured_activation(self, bound):
        instructions = bound["instructions"]
        child, = host_events.stop_rollouts(instructions["recipient"]["thread"])
        with child.open() as stream:
            native = [json.loads(line) for line in stream]
        call = next(row["payload"] for row in native if row.get("type") == "response_item" and
                    row["payload"].get("type", "").endswith("_call"))
        args = native_processes.codex_shell_arguments(call)
        self.assertEqual(str(self.project), args.get("workdir", str(self.project)))
        self.assertEqual(["cat", "--", instructions["activation_file"]], shlex.split(args["cmd"]))
        output, = (row["payload"] for row in native if row.get("type") == "response_item"
                   and native_tools.codex_call_result_matches(call, row["payload"]))
        authority = Path(instructions["activation_file"]).read_bytes().decode()
        text = native_processes.codex_success_text(output)
        self.assertIsNotNone(text)
        self.assertEqual(authority.replace("\r\n", "\n").removesuffix("\n"),
                         text.replace("\r\n", "\n").removesuffix("\n"))
        return authority

    def test_original_large_activation_compact_pages_for_both_hosts(self):
        original = Path(self.review["instructions"]["activation_file"]).read_bytes()
        rows = [json.loads(line) for line in original.decode().splitlines() if len(line) > 30_000 and line.startswith("[")]
        self.assertEqual(len(rows), 1)
        changes = rows[0]
        self.assertGreater(len(original), 1_000_000)
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                pm = host + ":" + str(uuid4())
                marker = "xy-" + uuid4().hex
                folder = session_flow.location(self.project, pm)
                folder.mkdir(mode=0o700, parents=True)
                # The normal compact producer uses the same exact original
                # payload, with a new isolated marker and private folder.
                profile = session_roles.resolve(self.project, pm, {"role": "xy-backend"}, "reviewer", "injected")
                binding = dict(marker=marker, kind="reviewer", shared_nonce="isolated-test", host_permissions=True, shared_workspace=True,
                               workspace=str(self.project), profile=profile, review_changes=changes)
                task = dict(id="replay", revision=1, approval={"scope": self.review["scope"]},
                            delivery={"repositories": self.review["repositories"]})
                ref = session_flow._compact_review_handoff(self.project, pm, task, binding,
                                                           self.review["instructions"].get("review_context", []),
                                                           self.review["instructions"].get("review_runs", []))
                self.assertTrue(ref)
                core, (_, skills) = session_roles.bound_activation_bundle(binding)
                activation = folder / (marker + ".activation.txt")
                private_storage.store_handoff(activation, core.encode(), plan_folder=folder, native_limit=True)
                files = private_storage.review_handoff_files(folder, marker, ref)
                recovered = sections(ref)
                self.assertEqual(changes, recovered["review_changes"])
                self.assertEqual(self.review["scope"], recovered["scope"])
                self.assertEqual(changes[0]["repositories"], self.review["repositories"])
                self.assertNotIn("repositories", recovered)
                self.assertLess(len(core.encode()), 45_000)
                sizes = [Path(path).stat().st_size for path in files]
                self.assertLess(max(sizes), private_storage.MAX_CODEX_HANDOFF_BYTES)
                page = Path(list(files)[-1])
                saved = page.read_bytes()
                page.unlink()
                with self.assertRaises(TaskGraphError):
                    private_storage.review_handoff_files(folder, marker, ref)
                page.write_bytes(saved + b"corrupt")
                page.chmod(0o600)
                with self.assertRaises(TaskGraphError):
                    private_storage.review_handoff_files(folder, marker, ref)
                proofs = list((folder / "handoff-ownership").iterdir())
                if host == "codex":
                    old_output = next(item["aggregated_output"] for item, value in self.active if value is self.review)
                    info = dict(activation_file=str(activation), review_handoff=ref, skill_files=[name for name, _ in skills])
                    message = session_flow._shared_codex_message(binding, info, self.review["scope"], None, core)
                    print(f"captured old bind output {len(old_output.encode())} B; new bound child message {len(message.encode())} B")
                print(f"{host}: original activation {len(original)} B; new core {len(core.encode())} B; "
                      f"evidence {len(files)} files / {sum(sizes)} B / max {max(sizes)} B; ownership "
                      f"{len(proofs)} files / {sum(path.stat().st_size for path in proofs)} B; original repositories "
                      f"{len(json.dumps(self.review['repositories'], ensure_ascii=False).encode())} B stored once")

        # 原故障记录没有隔离包；精确保留捕获的前后文件摘要与仓库清单，投影到真实隔离生产入口。
        self.assertEqual(len(changes), 1)
        row = changes[0]
        pm, marker = "codex:" + str(uuid4()), "xy-" + uuid4().hex
        folder = self.home / "isolated-replay"
        folder.mkdir(mode=0o700)
        workspace = folder / marker
        workspace.mkdir(mode=0o700)
        binding = dict(marker=marker, workspace=str(workspace), codex_resume=True, kind="reviewer",
                       agent="isolated-reviewer", thread=str(uuid4()),
                       profile=session_roles.resolve(self.project, pm, {"role": "xy-backend"}, "reviewer", "injected"))
        originals = self.review["instructions"].get("review_runs", [])
        task = dict(id="replay", revision=1, approval={"scope": self.review["scope"], "digest": row["approval"]},
                    source_baseline={"files": {name: values["before"] for name, values in row["files"].items()}},
                    git_bases={}, writer="captured-writer", writer_workspace=str(self.project),
                    delivery=dict(snapshot={"files": {name: values["after"] for name, values in row["files"].items()}},
                                  changed=list(row["files"]), repositories=row["repositories"], runs=originals))
        _, packet = session_flow._review_packet(self.project, task, binding)
        with patch.object(session_flow, "_shared_review_context", return_value=self.review["instructions"].get("review_context", [])):
            reference, small = session_flow._isolated_review_handoff(self.project, pm, task, binding)
            expected = session_flow._isolated_review_sections(self.project, task, packet)
        self.assertIsNone(small)
        self.assertEqual(expected, sections(reference))
        reconstructed = sections(reference)
        self.assertEqual(row["files"], {name: {"before": reconstructed["source_baseline"]["files"][name],
                                               "after": reconstructed["delivery"]["snapshot"]["files"][name]}
                                       for name in reconstructed["delivery"]["changed"]})
        self.assertEqual(self.review["repositories"], reconstructed["delivery"]["repositories"])
        files = private_storage.review_handoff_files(folder, marker, reference,
                    required_fields=private_storage.REVIEW_PACKET_FIELDS, expected_sections=expected)
        activation, _ = session_roles.bound_activation_bundle(binding)
        sizes = [Path(path).stat().st_size for path in files]
        print(f"captured-scale isolated projection: old packet {len(private_storage.plan_objects.body(packet))} B; "
              f"new core {len(activation.encode())} B; {len(files)} files / {sum(sizes)} B / max {max(sizes)} B")

    def test_actual_opaque_reuse_stop_and_offline_guard_recovery(self):
        profile = self.profile()
        fields = ("marker", "kind", "task_id", "reuse", "host_permissions", "native_tool_evidence", "shared_workspace",
                  "agent", "thread", "initial_marker", "previous_marker", "workspace", "launch_contract")
        binding = dict({key: self.retry[key] for key in fields}, profile=profile)
        self.assertEqual(binding["initial_marker"], self.first["marker"])
        self.assertEqual(binding["agent"], "/root/" + self.first["task_name"])
        original_paths = {thread: host_events.stop_rollouts(thread) for thread in (self.pm[6:], binding["thread"])}
        self.assertTrue(all(len(paths) == 1 for paths in original_paths.values()))
        copies = {}
        for thread, paths in original_paths.items():
            destination = self.home / (thread + ".jsonl")
            shutil.copyfile(paths[0], destination)
            destination.chmod(0o600)
            copies[thread] = [destination]
        with patch.object(host_events, "stop_rollouts", side_effect=lambda thread: list(copies.get(thread, []))):
            session_native.verify_protection(self.project, self.pm, binding, result="STOPPED")
            for wrong in (dict(agent="/root/wrong"), dict(workspace=str(self.home)), dict(thread=self.pm[6:])):
                with self.subTest(wrong=wrong), self.assertRaises(TaskGraphError):
                    session_native.verify_protection(self.project, self.pm, dict(binding, **wrong), result="STOPPED")
            settle = next(value for _, value in outputs("settle") if value.get("status") == "reconciled")
            retained, = settle["retained"]
            owner = retained["owner"]
            generation = int(owner.rsplit("/", 1)[-1])
            self.assertEqual(retained["code"], "native_evidence_pending")
            original_view = next(value for _, value in self.active if value.get("tasks") and
                                 value["tasks"][0].get("status") == "starting" and value["tasks"][0].get("binding", {}).get("reuse"))
            original_guard, = original_view["guards"]
            locks = original_guard["locks"]
            # Exact original owner, revision and task generation, with a fresh
            # isolated arbiter token. The protected originals remain untouched.
            token = write_guard.acquire(self.project, owner, locks)
            scope = self.writer["scope"]
            task = dict(scope, generation=generation, status="starting", binding=binding,
                        guard={"owner": owner, "token": token}, locks=locks)
            with session_flow._plan(self.project, self.pm, write=True) as (state, save):
                state["tasks"][task["id"]] = task
                save()
            child = copies[binding["thread"]][0]
            full = child.read_bytes()
            for damaged in (full.replace(binding["marker"].encode(), b"xy-" + b"0" * 32),
                            full + b'{"type":"event_msg","payload":{"type":"task_started","turn_id":"in-flight"}}\n'):
                child.write_bytes(damaged)
                with self.assertRaises(TaskGraphError):
                    session_native.verify_protection(self.project, self.pm, binding, result="STOPPED")
                result = session_flow.change(self.project, self.pm, "recover", {}, require_existing=True)
                self.assertTrue(result["retained"])
                self.assertTrue(write_guard.held(self.project, owner, token))
            child.write_bytes(full)
            parent = copies[self.pm[6:]][0]
            parent_original = parent.read_bytes()
            prior_followup = next(line for line in parent_original.splitlines(keepends=True)
                                  if (payload := json.loads(line).get("payload", {})).get("namespace") == "collaboration"
                                  and payload.get("name") == "followup_task" and binding["agent"] in payload.get("arguments", ""))
            stamp = native_generation.stop_stamp(self.pm, binding)
            parent.write_bytes(parent_original + prior_followup)
            self.assertNotEqual(stamp, native_generation.stop_stamp(self.pm, binding))
            ambiguous = session_flow.change(self.project, self.pm, "recover", {}, require_existing=True)
            self.assertTrue(ambiguous["retained"])
            self.assertTrue(write_guard.held(self.project, owner, token))
            parent.write_bytes(parent_original)
            # Original identity and generation are mandatory; a locally wrong
            # arbiter token must preserve the true generation and report conflict.
            with session_flow._plan(self.project, self.pm, write=True) as (state, save):
                state["tasks"][task["id"]]["guard"]["token"] = "0" * 64
                save()
            rejected = session_flow.change(self.project, self.pm, "recover", {}, require_existing=True)
            self.assertEqual(rejected["retained"][0]["next_action"], "inspect_reservation")
            release = dict(id=task["id"], release=dict(marker=binding["marker"],
                           evidence="STOPPED receipt from " + binding["thread"]))
            with self.assertRaises(TaskGraphError):
                session_flow.change(self.project, self.pm, "abandon", release, require_existing=True)
            self.assertTrue(write_guard.held(self.project, owner, token))
            with session_flow._plan(self.project, self.pm, write=True) as (state, save):
                state["tasks"][task["id"]]["guard"]["token"] = token
                save()
            child.unlink()
            with self.assertRaises(TaskGraphError):
                session_native.verify_protection(self.project, self.pm, binding, result="STOPPED")
            missing = session_flow.change(self.project, self.pm, "recover", {}, require_existing=True)
            self.assertTrue(missing["retained"])
            self.assertTrue(write_guard.held(self.project, owner, token))
            child.write_bytes(full)
            child.chmod(0o600)
            result = session_flow.change(self.project, self.pm, "recover", {}, require_existing=True)
            self.assertFalse(result["recovered"])
            self.assertEqual([owner], [row["owner"] for row in result["retained"]])
            self.assertTrue(write_guard.held(self.project, owner, token))
            session_native.verify_protection(self.project, self.pm, binding, result="STOPPED")
            abandoned = session_flow.change(self.project, self.pm, "abandon", release, require_existing=True)
            self.assertEqual("queued", abandoned["status"])
            self.assertFalse(write_guard.view(self.project))
            repeated = session_flow.change(self.project, self.pm, "recover", {}, require_existing=True)
            self.assertEqual([task["id"]], repeated["ready"])
            self.assertFalse(repeated["recovered"])
            self.assertFalse(repeated["retained"])
            self.assertFalse(repeated.get("next_actions"))
        self.assertTrue(all(records.digest(copies[thread][0].read_bytes()) == records.digest(paths[0].read_bytes())
                            for thread, paths in original_paths.items()))
        print("original missing-followup/native_evidence_pending replay: verified native identities and isolated release; repeat is idempotent; wrong generation and in-flight retain")


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path)
    args, remaining = parser.parse_known_args()
    EVIDENCE = args.evidence_dir.resolve(strict=True) if args.evidence_dir else None
    unittest.main(argv=[__file__, *remaining])
