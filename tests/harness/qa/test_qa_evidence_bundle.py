"""Verify candidate selection and retained subprocess evidence at the existing handoff edges."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import errno
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import sys
from textwrap import dedent
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import qa_handoff_cli
from lib.harness.dispatch import qa_settlement, task_pool, writer_to_qa
from lib.documents.standard_paths import builtin_source_path
from lib.documents.validate_project_docs import builtin_standard_rule_catalog
from lib.harness.qa import applicable_standards, verification_evidence
from lib.harness.task_graph import cli, records
from tests.harness.dispatch import test_writer_qa_handoff as fixtures
from tests.harness.dispatch import test_qa_settlement as settlement_fixtures
from tests.harness.qa.acceptance_fixtures import project_check, run_rows


GOOD = {"run": "test -s src/one && printf 'complete stdout\\n'; printf 'complete stderr\\n' >&2",
        "expected": "stdout and stderr", "inputs": ["src/one"]}
PIPE_FAILURE = "printf 'partial output\\n'; (exit 7) | cat"
EXPECTED_NONZERO = {"run": "printf 'expected diagnostic\\n'; exit 3", "expected": "exit 3",
                    "inputs": ["src/one"]}
REVIEW = {"run": 'test -s src/one && printf "%s\\n" "${CLAUDE_CODE_MESSAGING_SOCKET+x}${CLAUDE_CODE_MESSAGING_TOKEN+x}'
                 '${CLAUDE_PID+x}${CODEX_TOOL_CALL_ID+x}${CODEX_THREAD_ID+x}" "$AWF_FIXTURE_REVIEW_MODE"',
          "expected": "exit 0", "inputs": ["src/one"]}


class _LoopbackFixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/identity":
            status, body = 200, str(os.getpid()).encode()
        elif self.path == "/health":
            status, body = 200, b"healthy"
        elif self.path == "/private" and self.headers.get("Authorization") == "Fixture synthetic":
            status, body = 200, b"authorized"
        else:
            status, body = 401, b"denied"
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class QAEvidenceBundleTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.WriterQAHandoffTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def _start(self, *checks, reviewer_checks=None, **options):
        self.fixture.start(checks=list(checks), reviewer_checks=reviewer_checks, **options)
        self.pack = self.fixture.write("run-writer-pack.json", cli.export_current_task_pack(
            self.fixture.load(), "api", root=self.fixture.root, record_path=self.fixture.original))

    def _args(self, pack, agent, *, original=None):
        return ["--task-pack", pack["path"], "--task-pack-sha256", pack["sha256"],
                "--record", str(original or self.fixture.original), "--pm-id", self.fixture.pm, "--agent-id", agent]

    def _invoke(self, *arguments):
        output, error = StringIO(), StringIO()
        with patch.object(sys, "argv", ["qa-handoff", *arguments]), redirect_stdout(output), redirect_stderr(error):
            result = qa_handoff_cli.main()
        return result, json.loads(output.getvalue() or error.getvalue())

    def _run(self, command, timeout="10"):
        code, result = self._invoke("run-verification", *self._args(self.pack, self.fixture.agent),
                                    "--check-command", command, "--timeout", timeout)
        self.assertEqual(0, code, result)
        return result

    def _check(self, result, *, pack=None, agent=None):
        return self._invoke("check-verification", *self._args(pack or self.pack, agent or self.fixture.agent),
                            "--input", result["evidence"]["path"], "--evidence-sha256", result["evidence"]["sha256"])

    def _assert_check_blocked(self, result, reason, stage, action):
        self.assertEqual(("blocked", "unchanged", reason, stage, action),
                         tuple(result[key] for key in ("status", "retained_state", "reason", "stage", "next_action")))
        self.assertTrue(result["recovery"].strip())
        self.assertNotIn(str(self.fixture.root.parent), json.dumps(result))

    def _decisions(self, pack):
        bound = records.decode(Path(pack["path"]).read_bytes())
        leaves = bound["standards_contract"]["leaves"]
        return {"task_pack_sha256": pack["sha256"], "audit_result": "PASS",
                "review_method": {"selected": "host-native-review", "capability_evidence": ["native:review"]},
                "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                                   "uncovered_audit_surfaces": []},
                "review_details": {**project_check(bound, self.fixture.root), "findings": [], "verification": []},
                "path_groups": [{"paths": ["src/one"], "rule_ids": [rule for leaf in leaves for rule in leaf["rule_ids"]],
                                 "reason": "Actual modified file"}],
                "rule_groups": [{"rule_ids": leaf["rule_ids"], "disposition": "pass", "evidence_refs": ["diff:src/one"],
                                 **({} if builtin_source_path(leaf["path"]) else {"severity": "hard"})}
                                for leaf in leaves]}

    def test_qe05_actual_exit_and_complete_log(self):
        self._start(GOOD, PIPE_FAILURE, EXPECTED_NONZERO)
        for command, code, status, expected in (
                (GOOD["run"], 0, "passed", b"complete stdout\ncomplete stderr\n"),
                (PIPE_FAILURE, 7, "failed", b"partial output\n"),
                (EXPECTED_NONZERO["run"], 3, "passed", b"expected diagnostic\n")):
            with self.subTest(command=command):
                result = self._run(command)
                log = Path(result["output"]["path"]).read_bytes()
                self.assertEqual((status, code, expected), (result["status"], result["exit_code"], log))
                self.assertEqual(records.digest(log), result["output"]["sha256"])
                self.assertEqual(0, self._check(result)[0])

    def test_qe05_structured_patch_file_preserves_literal_shell_syntax_and_rejects_malformed_json(self):
        f = self.fixture
        graph, _ = fixtures.writer_graph(f.root)
        good_graph = f.write("literal-patch-target.json", graph)
        bad_graph = f.write("malformed-patch-target.json", graph)
        literal = "Keep $(printf expanded), $FIXTURE_LABEL and `printf expanded` literal."
        good_patch = f.write("fixture literal patch.json", {"tasks": {"api": {"append": {"input_contracts": [literal]}}}})
        bad_patch = f.scratch / "fixture malformed patch.json"
        bad_patch.write_text('{"message": "$(printf expanded)"', encoding="utf-8")

        def update(original, patch_file):
            entry = Path(cli.__file__).resolve().parents[2] / "task_graph_cli.py"
            return shlex.join([sys.executable, "-B", str(entry), "update", "--root", str(f.root),
                               "--input", original["path"], "--expect-sha256", original["sha256"],
                               "--patch", str(patch_file)])

        valid = update(good_graph, good_patch["path"])
        invalid = update(bad_graph, bad_patch)
        self._start(valid, invalid)
        accepted = self._run(valid)
        self.assertEqual(("passed", 0), (accepted["status"], accepted["exit_code"]), accepted)
        updated = records.decode(Path(good_graph["path"]).read_bytes())
        self.assertIn(literal, updated["tasks"][0]["input_contracts"])
        rejected = self._run(invalid)
        self.assertEqual(("failed", 2), (rejected["status"], rejected["exit_code"]), rejected)
        diagnostic = json.loads(Path(rejected["output"]["path"]).read_bytes())
        self.assertIn("Expecting ',' delimiter", diagnostic["error"])
        self.assertEqual(bad_graph["sha256"], records.digest(Path(bad_graph["path"]).read_bytes()))

    def test_qe05_shell_path_required_step_optional_probe_and_interruption(self):
        f = self.fixture
        required = "printf 'required failed\\n' >&2 && (exit 4) && printf 'later success\\n'"
        optional = ("/usr/bin/grep -q missing src/one || { probe_status=$?; "
                    "if [ \"$probe_status\" -eq 1 ]; then printf 'optional probe: no match\\n'; "
                    'else exit "$probe_status"; fi; }')
        broken_probe = optional.replace("src/one", "src/missing")
        interrupted = "printf 'before interruption\\n'; kill -TERM \"$$\""
        cases = [(required, "failed", 4, b"required failed\n"),
                 (optional, "passed", 0, b"optional probe: no match\n"),
                 (broken_probe, "failed", 2, b"src/missing"),
                 (interrupted, "interrupted", None, b"before interruption\n")]
        zsh = shutil.which("zsh")
        if zsh:
            # zsh 的 path 会改 PATH。使用同一个空目录复现，并核对改用局部名称后仍可运行探查命令。
            empty = f.scratch / "empty-bin"
            empty.mkdir()
            for name, status, code, log in (("path", "failed", 127, b"command not found: grep"),
                                            ("patch_file", "passed", 0, b"fixture-path-ok\n")):
                command = shlex.join([zsh, "-f", "-c", f'PATH=/usr/bin:/bin; {name}=$1; '
                                      "printf 'fixture-path-ok\\n' | grep fixture-path-ok", "fixture", str(empty)])
                cases.append((command, status, code, log))
        self._start(*(case[0] for case in cases))
        for command, status, code, log in cases:
            with self.subTest(command=command):
                result = self._run(command)
                self.assertEqual((status, code), (result["status"], result["exit_code"]), result)
                self.assertIn(log, Path(result["output"]["path"]).read_bytes())

    def test_qe05_loopback_owner_precedes_health_and_authorization(self):
        try:
            server = HTTPServer(("127.0.0.1", 0), _LoopbackFixture)
        except PermissionError:
            self.skipTest("host sandbox does not permit an isolated IPv4 loopback listener")
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        address, port = server.server_address
        self.assertEqual("127.0.0.1", address)
        # 持有旧监听套接字时，后启动的进程无法占用同一端口。测试只关闭自己的夹具。
        with socket.socket() as competing_socket:
            with self.assertRaises(OSError) as failure:
                competing_socket.bind((address, port))
            self.assertEqual(errno.EADDRINUSE, failure.exception.errno)

        probe = dedent('''\
            import sys
            from http.client import HTTPConnection

            def get(route, headers=None):
                connection = HTTPConnection(sys.argv[1], int(sys.argv[2]), timeout=2)
                try:
                    connection.request("GET", route, headers=headers or {})
                    response = connection.getresponse()
                    return response.status, response.read()
                finally:
                    connection.close()

            if get("/identity") != (200, sys.argv[3].encode()):
                print("listener belongs to another instance", flush=True)
                raise SystemExit(4)
            assert get("/health") == (200, b"healthy")
            assert get("/private") == (401, b"denied")
            assert get("/private", {"Authorization": "Fixture synthetic"}) == (200, b"authorized")
            print("listener, health, anonymous denial, and authorization verified")
            ''')
        arguments = [sys.executable, "-I", "-B", "-c", probe, address, str(port)]
        wrong_owner = shlex.join([*arguments, str(os.getpid() + 1)])
        right_owner = shlex.join([*arguments, str(os.getpid())])
        self._start(wrong_owner, right_owner)
        for command, status, code, log in (
                (wrong_owner, "failed", 4, b"listener belongs to another instance\n"),
                (right_owner, "passed", 0, b"listener, health, anonymous denial, and authorization verified\n")):
            with self.subTest(owner=status):
                result = self._run(command)
                self.assertEqual((status, code), (result["status"], result["exit_code"]), result)
                self.assertEqual(log, Path(result["output"]["path"]).read_bytes())

    def test_qe06_reject_before_execution_preserve_timeout_and_detect_replaced_log(self):
        pending = "printf 'before timeout\\n'; sleep 20"
        self._start(GOOD, pending)
        unknown = "touch unauthorized"
        code, result = self._invoke("run-verification", *self._args(self.pack, self.fixture.agent),
                                    "--check-command", unknown)
        self.assertEqual(2, code, result)
        self.assertFalse((self.fixture.root / "unauthorized").exists())
        code, result = self._invoke("run-verification", *self._args(self.pack, "/root/wrong"),
                                    "--check-command", GOOD["run"])
        self.assertEqual(2, code, result)
        self.assertIn("native binding", result["error"])
        with fixtures.working_root(self.fixture.root.parent):
            self.assertEqual(2, self._invoke("run-verification", *self._args(self.pack, self.fixture.agent),
                                            "--check-command", GOOD["run"])[0])
        partial = self._run(pending, "0.2")
        self.assertEqual(("timed_out", None), (partial["status"], partial["exit_code"]))
        self.assertEqual(b"before timeout\n", Path(partial["output"]["path"]).read_bytes())
        success = self._run(GOOD["run"])
        code, result = self._check(success, agent="/root/wrong")
        self.assertEqual(2, code, result)
        self._assert_check_blocked(result, "verification_authority_unavailable", "identity",
                                   "recheck_original_bound_delivery")
        invalid = {"evidence": {**success["evidence"], "sha256": "0" * 64}}
        code, result = self._check(invalid)
        self.assertEqual(2, code, result)
        self._assert_check_blocked(result, "verification_evidence_unavailable", "capture", "locate_verification_evidence")
        Path(success["output"]["path"]).write_bytes(b"truncated")
        code, result = self._check(success)
        self.assertEqual(2, code, result)
        self.assertIn("fingerprint", result["error"])
        self._assert_check_blocked(result, "verification_log_invalid", "capture", "inspect_verification_log")

    def test_qe07_failed_check_reuses_its_exit_and_rejects_changed_or_missing_declared_input(self):
        # 输入在 Writer 授权范围外，只能由命令输入指纹发现变化；复核不得重复执行副作用。
        dependency = self.fixture.root / "private-input"
        dependency.write_text("original")
        counter = self.fixture.scratch / "calls"
        command = f"printf x >> {shlex.quote(str(counter))} && cat private-input && exit 7"
        self._start({"run": command, "expected": "exit 0", "inputs": ["private-input"]})
        before = self.fixture.sha
        failed = self._run(command)
        code, replay = self._check(failed)
        self.assertEqual((0, "failed", 7, "verification_failed", "execution"),
                         (code, replay["status"], replay["exit_code"], replay["reason"], replay["stage"]))
        for key in ("evidence", "output", "next_action", "recovery"):
            self.assertEqual(failed[key], replay[key])
        for changed in ("different", None):
            with self.subTest(changed=changed):
                if changed is None:
                    dependency.unlink()
                else:
                    dependency.write_text(changed)
                code, result = self._check(failed)
                self.assertEqual(2, code, result)
                self._assert_check_blocked(result, "verification_scope_changed", "scope", "recheck_verification_scope")
                self.assertNotIn(dependency.name, json.dumps(result))
        self.assertEqual("x", counter.read_text())
        self.assertEqual(before, self.fixture.sha)

    def test_qe07_reuse_unrelated_change_and_reject_environment_inputs_and_rule_changes(self):
        self._start(GOOD)
        run = self._run(GOOD["run"])
        (self.fixture.root / "unrelated.txt").write_text("other request")
        code, result = self._check(run)
        self.assertEqual((0, "matched"), (code, result.get("reuse")), result)
        for key in ("AWF_FIXTURE_ENVIRONMENT_CHANGE", "CODEX_FIXTURE_PROJECT_MODE"):
            with self.subTest(key=key), patch.dict(os.environ, {key: "1"}):
                code, result = self._check(run)
                self.assertEqual(2, code, result)
                self.assertIn("environment", result["error"])
        search_path = os.environ["PATH"] + os.pathsep + str(self.fixture.root / "another-toolchain")
        with patch.dict("os.environ", {"PATH": search_path}):
            code, result = self._check(run)
            self.assertEqual(2, code, result)
            self.assertIn("environment", result["error"])
            self._assert_check_blocked(result, "verification_environment_changed", "environment",
                                       "recheck_verification_environment")
        selected = self.fixture.root / "src/one"
        old = selected.read_bytes()
        selected.write_bytes(b"different reviewed bytes")
        code, result = self._check(run)
        self.assertEqual(2, code, result)
        self.assertIn("scope", result["error"])
        self._assert_check_blocked(result, "verification_scope_changed", "scope", "recheck_verification_scope")
        selected.write_bytes(old)
        rule = self.fixture.root / "docs/standards/GENERAL.md"
        rule.write_bytes(rule.read_bytes() + b"\nchanged")
        code, result = self._check(run)
        self.assertEqual(2, code, result)
        self.assertIn("source is stale", result["error"])
        self._assert_check_blocked(result, "verification_standards_changed", "standards",
                                   "recheck_verification_standards")
        self.assertTrue(Path(run["evidence"]["path"]).exists())

    def test_qe07_writer_publication_rejects_genuine_run_from_superseded_owned_bytes(self):
        f = self.fixture
        command = "test \"$(cat src/one)\" = 'delivered fixture'"
        self._start(command)
        old = self._run(command)
        self.assertEqual("passed", old["status"])
        (f.root / "src/one").write_text("no longer the tested content\n")
        current = self._run(command)
        self.assertEqual(("failed", 1), (current["status"], current["exit_code"]))
        self.assertEqual(2, self._check(old)[0])
        proof = f.make_verification(name="stale-run-current-files.json", task_pack=self.pack,
            checks=[{**old["check"], "run_evidence": old["evidence"]}])
        before = f.sha
        result = f.advance(verification=proof, scope=None, codex_rollout=f.rollout(verification=proof))
        self.assertEqual(("RUNNING", before), (result["writer"]["state"], f.sha), result)
        self.assertIn("scope", result["writer"]["reason"])

    def _bind_light_reviewer(self, writer_run):
        f = self.fixture
        verification = f.make_verification(name="light-run-verification.json", task_pack=self.pack,
            checks=[{**writer_run["check"], "run_evidence": writer_run["evidence"]}])
        readiness = f.advance(verification=verification, standards=None, capacity=fixtures.CAPACITY,
                              codex_rollout=f.rollout(verification=verification))
        self.assertEqual("ready", readiness["qa"]["status"], readiness)
        target = readiness["qa"]["target"]
        original = Path(target["record"])
        reviewer = "/root/light-reviewer"
        claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=target,
                                  expected=readiness["qa"]["record_sha256"])
        binding = task_pool.bind(f.root, f.pm, claim, {"host": "codex", "agent_id": reviewer})
        with task_pool._index(f.root, f.pm, create=False) as (_, index):
            snap, qa = writer_to_qa._read(f.root, index["records"], target)
            writer, _ = writer_to_qa._read(f.root, index["records"], f.target)
            complete = writer_to_qa._qa_pack(f.root, snap, qa, writer)
            standalone, _ = qa_settlement._current_pack(f.root, original, snap.source, qa)
        self.assertEqual(["requirements_approved"], complete["approved_gates"])
        self.assertEqual([], standalone["approved_gates"])
        complete_ref = f.write("light-complete-bound-pack.json", complete)
        standalone_ref = f.write("light-standalone-bound-pack.json", standalone)
        return target, reviewer, binding, complete_ref, standalone_ref

    def test_qe10_light_complete_pack_run_composes_and_settles_with_original_standalone_pack(self):
        self.enterContext(patch.dict("os.environ", {"AWF_FIXTURE_REVIEW_MODE": "fixture-project-mode"}))
        self._start(GOOD, reviewer_checks=[REVIEW], light=True, assessment="required")
        f = self.fixture
        unused_run = self._run(GOOD["run"])
        writer_run = self._run(GOOD["run"])
        target, reviewer, binding, complete_ref, standalone_ref = self._bind_light_reviewer(writer_run)
        original = Path(target["record"])
        args = self._args(complete_ref, reviewer, original=original)
        code, own_run = self._invoke("run-verification", *args, "--check-command", REVIEW["run"])
        self.assertEqual((0, "passed"), (code, own_run.get("status")), own_run)
        standalone_args = self._args(standalone_ref, reviewer, original=original)
        code, standalone_run = self._invoke("run-verification", *standalone_args, "--check-command", REVIEW["run"])
        self.assertEqual((0, "passed"), (code, standalone_run.get("status")), standalone_run)
        code, reuse = self._invoke("check-verification", *args, "--input", writer_run["evidence"]["path"],
                                   "--evidence-sha256", writer_run["evidence"]["sha256"])
        self.assertEqual((0, "matched"), (code, reuse.get("reuse")), reuse)
        decisions = self._decisions(standalone_ref)
        decisions["review_details"]["acceptance"] = run_rows([writer_run["evidence"]])
        prepared = f.write("light-decisions.json", {**decisions,
                           "verification_runs": [own_run["evidence"], writer_run["evidence"], standalone_run["evidence"]]})
        code, formal = self._invoke("compose", *self._args(standalone_ref, reviewer, original=original),
                                    "--input", prepared["path"])
        self.assertEqual(0, code, formal)
        self.assertEqual(standalone_ref["sha256"], formal["handoff_ref"]["task_pack_sha256"])
        self.assertEqual([REVIEW["run"], GOOD["run"], REVIEW["run"]],
                         [check["command"] for check in formal["review_details"]["verification"]])
        proof = {"task_pack": standalone_ref, "handoff": f.write("light-canonical-handoff.json", formal)}
        native = settlement_fixtures.QASettlementTest()
        native.native, native.owner, native.execution = f.native, f.owner, f.root
        native.thread, native.agent = str(uuid4()), reviewer
        forged = deepcopy(formal)
        unused_ref = unused_run["evidence"]
        forged["review_details"]["verification"] = [{"command": GOOD["run"], "exit_code": 0,
            "log_ref": f"verification-run:{unused_ref['path']}@{unused_ref['sha256']}"}]
        forged_proof = {"task_pack": standalone_ref, "handoff": f.write("light-unselected-run.json", forged)}
        invalid = qa_settlement.settle(f.root, f.pm, target, binding["sha256"], **forged_proof,
                                        codex_rollout=native.rollout(native.text(forged_proof)))
        self.assertEqual(("blocked", "RUNNING", binding["sha256"]),
                         (invalid["status"], invalid["state"], invalid["record_sha256"]), invalid)
        self.assertIn("verified delivery", invalid["reason"])
        writer_only = deepcopy(formal)
        writer_only["review_details"]["verification"] = writer_only["review_details"]["verification"][1:2]
        writer_only_proof = {"task_pack": standalone_ref, "handoff": f.write("light-writer-only.json", writer_only)}
        own_only = deepcopy(formal)
        own_only["review_details"]["verification"] = own_only["review_details"]["verification"][2:]
        own_only["review_details"]["acceptance"][0]["run_sha256"] = standalone_run["evidence"]["sha256"]
        own_only_ref = f.write("light-own-standalone-only.json", own_only)
        validate_args = ["validate", "--task-pack", standalone_ref["path"], "--input", own_only_ref["path"]]
        self.assertEqual(0, self._invoke(*validate_args)[0])
        original_writer = f.original.read_bytes()
        without_approval = records.decode(original_writer)
        without_approval["approved_gates"] = []
        f.original.write_text(json.dumps(without_approval))
        try:
            code, unavailable = self._invoke("run-verification", *standalone_args, "--check-command", REVIEW["run"])
            self.assertEqual(2, code, unavailable)
            self.assertIn("approvals", unavailable["error"])
            code, unavailable = self._invoke(*validate_args)
            self.assertEqual(2, code, unavailable)
            self.assertIn("approvals", unavailable["error"])
            stale = qa_settlement.settle(f.root, f.pm, target, binding["sha256"], **writer_only_proof,
                                          codex_rollout=native.rollout(native.text(writer_only_proof)))
            self.assertEqual(("blocked", "RUNNING", binding["sha256"]),
                             (stale["status"], stale["state"], stale["record_sha256"]), stale)
            self.assertIn("approvals", stale["reason"])
        finally:
            f.original.write_bytes(original_writer)
        result = qa_settlement.settle(f.root, f.pm, target, binding["sha256"], **proof,
                                      codex_rollout=native.rollout(native.text(proof)))
        self.assertEqual(("settled", "QA_PASSED"), (result["status"], result["state"]), result)
        replay = qa_settlement.settle(f.root, f.pm, target, result["record_sha256"])
        self.assertEqual(("replayed", result["state"]), (replay["status"], replay["state"]), replay)
        f.original.write_text(json.dumps(without_approval))
        try:
            replay = qa_settlement.settle(f.root, f.pm, target, result["record_sha256"])
            self.assertEqual(("replayed", result["state"]), (replay["status"], replay["state"]), replay)
            self.assertEqual(2, self._invoke(*validate_args)[0])
        finally:
            f.original.write_bytes(original_writer)
        archived = task_pool.archive(f.root, f.pm, str(f.original), f.sha)
        self.assertEqual("archived", archived["status"], archived)
        replay = qa_settlement.settle(f.root, f.pm, target, result["record_sha256"])
        self.assertEqual(("replayed", result["state"]), (replay["status"], replay["state"]), replay)
        self.assertEqual(0, self._invoke("validate", "--task-pack", standalone_ref["path"],
                                         "--input", proof["handoff"]["path"])[0])
        self.assertEqual(2, self._invoke(*validate_args)[0])

    def test_qe10_archive_before_settlement_blocks_live_light_runner_and_typed_receipt(self):
        self._start(GOOD, reviewer_checks=[REVIEW], light=True, assessment="required")
        f = self.fixture
        writer_run = self._run(GOOD["run"])
        target, reviewer, binding, _, standalone = self._bind_light_reviewer(writer_run)
        original = Path(target["record"])
        args = self._args(standalone, reviewer, original=original)
        code, own_run = self._invoke("run-verification", *args, "--check-command", REVIEW["run"])
        self.assertEqual((0, "passed"), (code, own_run.get("status")), own_run)
        decisions = self._decisions(standalone)
        decisions["review_details"]["acceptance"] = run_rows([writer_run["evidence"]])
        decisions["review_details"]["acceptance"][0]["run_sha256"] = own_run["evidence"]["sha256"]
        decisions = f.write("light-archive-active-decisions.json", {**decisions,
                            "verification_runs": [own_run["evidence"]]})
        code, formal = self._invoke("compose", *args, "--input", decisions["path"])
        self.assertEqual(0, code, formal)
        handoff = f.write("light-archive-active-handoff.json", formal)
        archived = task_pool.archive(f.root, f.pm, str(f.original), f.sha)
        self.assertEqual("archived", archived["status"], archived)

        code, blocked = self._invoke("run-verification", *args, "--check-command", REVIEW["run"])
        self.assertEqual(2, code, blocked)
        self.assertIn("registered", blocked["error"])
        code, blocked = self._invoke("check-verification", *args, "--input", own_run["evidence"]["path"],
                                     "--evidence-sha256", own_run["evidence"]["sha256"])
        self.assertEqual(2, code, blocked)
        self.assertIn("registered", blocked["error"])
        self._assert_check_blocked(blocked, "verification_authority_unavailable", "identity",
                                   "recheck_original_bound_delivery")
        code, blocked = self._invoke("validate", "--task-pack", standalone["path"], "--input", handoff["path"])
        self.assertEqual(2, code, blocked)
        self.assertIn("registered Light Writer", blocked["error"])

        native = settlement_fixtures.QASettlementTest()
        native.native, native.owner, native.execution = f.native, f.owner, f.root
        native.thread, native.agent = str(uuid4()), reviewer
        proof = {"task_pack": standalone, "handoff": handoff}
        blocked = qa_settlement.settle(f.root, f.pm, target, binding["sha256"], **proof,
                                       codex_rollout=native.rollout(native.text(proof)))
        self.assertEqual(("blocked", "RUNNING", binding["sha256"]),
                         (blocked["status"], blocked["state"], blocked["record_sha256"]), blocked)
        self.assertIn("registered Light Writer", blocked["reason"])

        legacy = deepcopy(formal)
        legacy["review_details"]["verification"][0]["log_ref"] = "native:manual-review-log"
        legacy_ref = f.write("light-archive-active-legacy.json", legacy)
        self.assertEqual(2, self._invoke("validate", "--task-pack", standalone["path"],
                                         "--input", legacy_ref["path"])[0])

    def test_qe01_qe02_qe03_explicit_scope_sources_and_missing_candidate(self):
        root = self.fixture.root
        source, _ = fixtures.writer_graph(root, second=True, web=True)
        writer, web, _, qa = source["tasks"]
        web_leaf = next(leaf for leaf in source["standards_contract"]["leaves"] if leaf["path"].endswith("/WEB.md"))
        web["surface_kind"] = "production_ui"
        web["controlled_document_access"]["documents"].append({
            **web_leaf, "applies_to": ["src/two"], "mode": "targeted", "reason": "Web target",
            "sections_or_queries": web_leaf["rule_ids"]})
        pack = {"task": qa, "standards_contract": deepcopy(source["standards_contract"]),
                "approved_gates": source["approved_gates"]}
        paths = ["src/one", "src/two", "src/index.ts"]
        result = applicable_standards.prepare(root, pack, writers=(writer, web), changed_paths=paths)
        by_rule = {row["rule_id"]: row for row in result["candidates"]}
        self.assertEqual(["src/two"], by_rule["eng-web-001"]["affected_paths"])
        self.assertEqual("eng-web-001", by_rule["eng-web-001"]["source_anchor"])
        self.assertEqual("needs_review", result["status"])
        self.assertTrue(any(row.get("path") == "src/index.ts" for row in result["issues"]))
        self.assertTrue(any(row.get("path") == "src/two" and row.get("domains") == ["design"]
                            for row in result["issues"]))
        from lib.harness.task_graph.standards import PACK_ROOT

        design = [dict(path=path, domain="design", content_fingerprint=row["content_fingerprint"],
                       rule_ids=[next(iter(row["rules"]))])
                  for path, row in builtin_standard_rule_catalog(PACK_ROOT).items() if row["domain"] == "design"]
        for leaf in design:
            pack["standards_contract"]["leaves"].append(leaf)
            web["controlled_document_access"]["documents"].append({
                **leaf, "applies_to": ["src/two"], "mode": "targeted", "reason": "Production UI rules",
                "sections_or_queries": leaf["rule_ids"]})
        from lib.harness.task_graph import standards
        with patch.object(standards, "read_file", wraps=standards.read_file) as reads:
            matched = applicable_standards.prepare(root, pack, writers=(writer, web), changed_paths=paths[:2])
        index = root / pack["standards_contract"]["index_path"]
        self.assertEqual(1, sum(call.args[0] == index for call in reads.call_args_list))
        explicit = [{k: v for k, v in web_leaf.items() if k != "domain"}]
        with patch.object(standards, "read_file", wraps=standards.read_file) as reads:
            applicable_standards.prepare(root, pack, writers=(writer, web), changed_paths=paths[:2], explicit=explicit)
        self.assertEqual(1, sum(call.args[0] == root / web_leaf["path"] for call in reads.call_args_list))
        verify = standards.qa_standards_verifier(pack, root)
        verify(explicit)
        with self.assertRaisesRegex(ValueError, "stale"):
            verify([dict(explicit[0], content_fingerprint="0" * 64)])
        with self.assertRaisesRegex(ValueError, "omits applicable"):
            verify([dict(explicit[0], rule_ids=["missing-rule"])])
        self.assertEqual("matched", matched["status"], matched)
        shared = [candidate for candidate in matched["candidates"]
                  if candidate["affected_paths"] == paths[:2]]
        self.assertTrue(shared)
        self.assertEqual({leaf["path"] for leaf in design}, {row["path"] for row in matched["candidates"]
                                                             if row["domain"] == "design"})
        pack["standards_contract"]["leaves"].remove(web_leaf)
        result = applicable_standards.prepare(root, pack, writers=(writer, web), changed_paths=paths[:2])
        self.assertTrue(any("omits applicable" in issue.get("detail", "") for issue in result["issues"]))
        pack["standards_contract"]["leaves"].append(web_leaf)
        (root / web_leaf["path"]).unlink()
        result = applicable_standards.prepare(root, pack, writers=(writer, web), changed_paths=paths[:2])
        self.assertTrue(any("is stale" in issue.get("detail", "") for issue in result["issues"]))
        without_mapping = applicable_standards.prepare(root, pack, writers=(writer,), changed_paths=paths[:1])
        self.assertNotIn("eng-web-001", [candidate["rule_id"] for candidate in without_mapping["candidates"]])

    def test_qe04_qe08_physical_review_pack_and_genuine_writer_evidence(self):
        self.enterContext(patch.dict("os.environ", {"AWF_FIXTURE_REVIEW_MODE": "fixture-project-mode"}))
        self._start(GOOD, reviewer_checks=[REVIEW])
        with patch.dict(os.environ, CODEX_THREAD_ID=self.fixture.child):
            unused_run = self._run(GOOD["run"])
            writer_run = self._run(GOOD["run"])
            self.assertEqual(self.fixture.child, os.environ["CODEX_THREAD_ID"])
        verification = self.fixture.make_verification(name="run-writer-verification.json", task_pack=self.pack,
            checks=[{**writer_run["check"], "run_evidence": writer_run["evidence"]}])
        with patch.dict("os.environ", {"AWF_FIXTURE_PM_ONLY": "publication-environment"}):
            readiness = self.fixture.advance(verification=verification, standards=None, capacity=fixtures.CAPACITY,
                                             codex_rollout=self.fixture.rollout(verification=verification))
        self.assertEqual("ready", readiness["qa"]["status"], readiness)
        self.assertEqual("matched", readiness["qa"]["standards"]["status"])
        target = readiness["qa"]["target"]
        _, preflight = self._invoke("preflight-standards", "--task-pack", readiness["qa"]["pack"]["path"],
                                    "--record", target["record"], "--pm-id", self.fixture.pm)
        self.assertEqual("matched", preflight["status"], preflight)
        reviewer = "/root/independent-reviewer"
        self.assertEqual(2, self._invoke("run-verification", *self._args(readiness["qa"]["pack"], reviewer),
                                        "--check-command", REVIEW["run"])[0])
        claim = task_pool.operate(self.fixture.root, self.fixture.pm, "claim", fixtures.CAPACITY,
                                  target=target, expected=self.fixture.sha)
        task_pool.bind(self.fixture.root, self.fixture.pm, claim, {"host": "codex", "agent_id": reviewer})
        review_thread = str(uuid4())
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=review_thread))
        pack = self.fixture.write("run-reviewer-pack.json", cli.export_current_task_pack(
            self.fixture.load(), "qa", root=self.fixture.root, record_path=self.fixture.original))
        transport = {"CLAUDE_CODE_MESSAGING_SOCKET": "old-socket", "CLAUDE_CODE_MESSAGING_TOKEN": "old-token",
                     "CLAUDE_PID": "101", "CODEX_TOOL_CALL_ID": "old-call"}
        resumed_transport = {key: "resumed-" + value for key, value in transport.items()}
        with patch.dict("os.environ", transport):
            code, reviewer_run = self._invoke("run-verification", *self._args(pack, reviewer),
                                              "--check-command", REVIEW["run"])
        self.assertEqual(0, code, reviewer_run)
        with patch.dict("os.environ", resumed_transport):
            code, resumed = self._check(reviewer_run, pack=pack, agent=reviewer)
            self.assertEqual((0, "matched"), (code, resumed.get("reuse")), resumed)
        self.assertEqual(b"\nfixture-project-mode\n", Path(reviewer_run["output"]["path"]).read_bytes())
        with patch.dict("os.environ", {"AWF_FIXTURE_REVIEW_MODE": "different-project-mode"}):
            code, stale = self._check(reviewer_run, pack=pack, agent=reviewer)
            self.assertEqual(2, code, stale)
            self.assertIn("environment", stale["error"])
        self.assertEqual(2, self._check(writer_run, pack=pack, agent=self.fixture.agent)[0])
        code, checked = self._check(writer_run, pack=pack, agent=reviewer)
        self.assertEqual((0, "matched"), (code, checked.get("reuse")), checked)
        self.assertEqual(review_thread, os.environ["CODEX_THREAD_ID"])
        decisions = {"audit_result": "PASS", "review_details": {"findings": [], "verification": []},
                     "verification_runs": [writer_run["evidence"], reviewer_run["evidence"]]}
        with patch.dict("os.environ", resumed_transport):
            resolved = verification_evidence.compose(self.fixture.root, self.fixture.pm, self.fixture.original,
                                                     reviewer, pack, decisions)
        self.assertEqual([GOOD["run"], REVIEW["run"]], [row["command"] for row in resolved["review_details"]["verification"]])
        self.assertEqual([], decisions["review_details"]["verification"])
        self.assertEqual("RUNNING", self.fixture.load()["tasks"][-1]["state"])
        bound = records.decode(Path(pack["path"]).read_bytes())
        rules = [rule for leaf in bound["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        decisions["review_details"]["acceptance"] = run_rows([writer_run["evidence"]])
        decisions["review_details"].update(project_check(bound, self.fixture.root))
        decisions.update(task_pack_sha256=pack["sha256"],
                         review_method={"selected": "host-native-review", "capability_evidence": ["native:review"]},
                         skill_evidence={"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                                         "uncovered_audit_surfaces": []},
                         path_groups=[{"paths": ["src/one"], "rule_ids": rules, "reason": "Actual modified file"}],
                         rule_groups=[{"rule_ids": leaf["rule_ids"], "disposition": "pass", "evidence_refs": ["diff:src/one"],
                                       **({} if builtin_source_path(leaf["path"]) else {"severity": "hard"})}
                                      for leaf in bound["standards_contract"]["leaves"]])

        def compose(name, value):
            source = self.fixture.write(name, value)
            return self._invoke("compose", *self._args(pack, reviewer), "--input", source["path"])

        code, formal = compose("qa-run-decisions.json", decisions)
        self.assertEqual(0, code, formal)
        receipt = self.fixture.write("qa-run-handoff.json", formal)
        self.assertEqual(0, self._invoke("validate", "--input", receipt["path"], "--task-pack", pack["path"])[0])
        unlinked = deepcopy(formal)
        ref = unused_run["evidence"]
        unlinked["review_details"]["verification"][0]["log_ref"] = f"verification-run:{ref['path']}@{ref['sha256']}"
        unlinked_receipt = self.fixture.write("qa-run-unselected-handoff.json", unlinked)
        code, rejected = self._invoke("validate", "--input", unlinked_receipt["path"], "--task-pack", pack["path"])
        self.assertEqual(2, code, rejected)
        self.assertIn("verified delivery", rejected["error"])

        incomplete = deepcopy(decisions)
        required = bound["standards_contract"]["required_engineering_rule_ids"][0]
        group = next(row for row in incomplete["rule_groups"] if required in row["rule_ids"])
        group["rule_ids"].remove(required)
        if not group["rule_ids"]:
            incomplete["rule_groups"].remove(group)
        incomplete["path_groups"][0]["rule_ids"].remove(required)
        self.assertEqual(2, compose("incomplete-pass.json", incomplete)[0])
        findings = [{"severity": "P1", "blocking": True, "detail": "Fixture rule requires follow-up",
                     "evidence_refs": ["diff:src/one"], "owner_role": "pm", "next_step": "Check the missing rule"}]
        fail = deepcopy(decisions)
        fail.update(audit_result="FAIL")
        fail["review_details"]["findings"] = findings
        code, failed_receipt = compose("explicit-fail.json", fail)
        self.assertEqual((0, "FAIL"), (code, failed_receipt.get("audit_result")), failed_receipt)
        self.assertEqual(findings, failed_receipt["review_details"]["findings"])
        output = Path(reviewer_run["output"]["path"])
        original = output.read_bytes()
        output.write_bytes(b"replacement")
        self.assertEqual(2, self._invoke("validate", "--input", receipt["path"], "--task-pack", pack["path"])[0])
        output.write_bytes(original)
        output.unlink()
        Path(reviewer_run["evidence"]["path"]).unlink()
        self.assertEqual(0, self._invoke("validate", "--input", receipt["path"], "--task-pack", pack["path"])[0])
        f = self.fixture
        native = settlement_fixtures.QASettlementTest()
        native.native, native.owner, native.execution = f.native, f.owner, f.root
        native.thread, native.agent = review_thread, reviewer
        proof = {"task_pack": pack, "handoff": receipt}
        result = qa_settlement.settle(f.root, f.pm, target, f.sha, **proof,
                                      codex_rollout=native.rollout(native.text(proof)))
        self.assertEqual(("settled", "QA_PASSED"), (result["status"], result["state"]), result)
        archived = task_pool.archive(f.root, f.pm, str(f.original), f.sha)
        self.assertEqual("archived", archived["status"], archived)
        self.assertEqual(0, self._invoke("validate", "--input", receipt["path"], "--task-pack", pack["path"])[0])
