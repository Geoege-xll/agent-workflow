"""The current Harness uses its declared component and native receipt boundaries."""
import ast
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from lib.harness.dispatch import session_auto_evidence
from lib.harness.qa.session_delivery import verify_origin
from lib.hosts.native_tools import select_receipts
from lib.runtime.contracts import TaskGraphError
from lib.runtime.record_io import digest

ROOT = Path(__file__).resolve().parents[3]


def local_imports(path):
    """Resolve imports in module bodies as well as lazy function imports."""
    package = path.relative_to(ROOT).parts[:-1]
    for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            name = node.args[0].value
            if isinstance(name, str) and (isinstance(node.func, ast.Name) and node.func.id == "__import__"
                                           or isinstance(node.func, ast.Attribute) and node.func.attr == "import_module"):
                yield name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                prefix = ".".join(package[:len(package) - node.level + 1])
                module = ".".join(filter(None, (prefix, node.module)))
            else:
                module = node.module
            if module:
                yield module
                yield from (module + "." + alias.name for alias in node.names)


class BoundaryTest(unittest.TestCase):
    def test_components_do_not_import_harness(self):
        for folder in ("hosts", "runtime", "skills", "documents", "prototype"):
            for path in (ROOT / "lib" / folder).glob("*.py"):
                with self.subTest(path=path.name):
                    self.assertFalse([name for name in local_imports(path)
                                      if name == "lib.harness" or name.startswith("lib.harness.")])

    def test_runtime_assembly_includes_component_dependencies(self):
        # Import the builder's declarations only; never call payload/build or install.
        spec = importlib.util.spec_from_file_location("boundary_builder", ROOT / "packaging/build_plugin.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        source = ast.parse((ROOT / "packaging/build_plugin.py").read_bytes())
        payload = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "payload")
        exact = {"lib/" + name for name in builder.LIB_FILES}
        exact.update("lib/hosts/" + name for name in builder.HOST_LIB_FILES)
        self.assertEqual(len(builder.HOST_LIB_FILES), len(set(builder.HOST_LIB_FILES)))
        for name, prefix in (("LIB_FILES", "lib/"), ("HOST_LIB_FILES", "lib/hosts/")):
            loop = next(node for node in ast.walk(payload) if isinstance(node, ast.For)
                        and isinstance(node.iter, ast.Name) and node.iter.id == name)
            self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                                and node.func.id == "copy" and isinstance(node.args[0], ast.BinOp)
                                and isinstance(node.args[0].left, ast.Constant) and node.args[0].left.value == prefix
                                for node in ast.walk(loop)))
        tree_loop = next(node for node in ast.walk(payload) if isinstance(node, ast.For)
                        and isinstance(node.target, ast.Name) and node.target.id == "folder"
                        and isinstance(node.iter, ast.Tuple))
        for node in tree_loop.iter.elts:
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("lib/"):
                exact.update(builder.tree_files(ROOT, node.value))
        agy = {name for name in builder.HOST_RESOURCE_TARGETS["antigravity"] if name.startswith("lib/hosts/")}
        self.assertFalse(exact & agy)
        exact.add("lib/harness/dispatch/harness_cli.py")  # Explicit single-link copy in payload.
        for folder in ("hosts", "runtime", "skills", "documents", "prototype", "harness/dispatch", "harness/qa"):
            for path in (ROOT / "lib" / folder).glob("*.py"):
                relative = path.relative_to(ROOT).as_posix()
                with self.subTest(path=relative):
                    self.assertTrue(relative in exact or relative in agy)
                    for module in local_imports(path):
                        candidate = ROOT / (module.replace(".", "/") + ".py")
                        if module.startswith("lib.") and candidate.is_file():
                            dependency = candidate.relative_to(ROOT).as_posix()
                            self.assertTrue(dependency in exact or dependency in agy, dependency)


def codex_pair(command, cid, *, code=0, cwd=None):
    args = dict(cmd=command)
    if cwd:
        args["workdir"] = str(cwd)
    return [dict(type="response_item", payload=dict(type="custom_tool_call", call_id=cid,
                    name="exec", namespace="functions", input=f"text(await tools.exec_command({json.dumps(args)}))")),
            dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=cid,
                    output=[dict(type="input_text", text="Script completed"),
                            dict(type="input_text", text=json.dumps(dict(exit_code=code, output="result")))]))]


def codex_event(kind, **fields):
    return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))


class CurrentGroupTest(unittest.TestCase):
    marker = "xy-current"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.binding = dict(marker=self.marker, agent="child", thread="thread", workspace=str(self.root))
        self.start = codex_event("task_started")
        self.end = codex_event("task_complete", last_agent_message="DELIVERED " + self.marker)

    def prepare(self, events, commands, host="codex"):
        return session_auto_evidence.prepare(self.root, host + ":owner", self.binding,
                                            events, commands, terminal=(host, "DELIVERED", self.marker))

    def manual(self, events, commands, runs, bodies, host="codex"):
        submitted = []
        for index, (run, body) in enumerate(zip(runs, bodies, strict=True)):
            path = self.root / f"capture-{index}.jsonl"
            path.write_bytes(body)
            submitted.append(dict(run, path=path.name, sha256=digest(body)))
        return verify_origin(self.root, dict(runs=submitted), events, cwd=str(self.root),
                             approved_commands=commands, terminal=(host, "DELIVERED", self.marker))

    def test_latest_receipt_per_command_is_shared_by_manual_and_auto(self):
        first = [*codex_pair("first", "a"), *codex_pair("second", "b")]
        final = [*codex_pair("first", "c"), *codex_pair("second", "d")]
        commands = ["first", "second"]
        events = [self.start, *first, *final, self.end]
        runs, bodies, ids = self.prepare(events, commands)
        self.assertEqual(frozenset({"c", "d"}), ids)
        self.assertEqual(ids, self.manual(events, commands, runs, bodies))
        old_runs, old_bodies, _ = self.prepare([self.start, *first, self.end], commands)
        with self.assertRaises(TaskGraphError):
            self.manual(events, commands, old_runs, old_bodies)
        self.assertEqual(ids, self.manual(events, commands[::-1], runs[::-1], bodies[::-1]))
        for good, expected in (
                ([*first, *final[:-2]], {"c", "b"}),
                ([*first, *final[2:], *final[:2]], ids),
                ([*codex_pair("first", "a", code=1), *first[2:], *final], ids),
                ([*first, *final[:2], *codex_pair("other", "x"), *final[2:]], ids),
                ([*first, *final, *codex_pair("second", "e")], {"c", "e"})):
            rows = [self.start, *good, self.end]
            accepted, data, chosen = self.prepare(rows, commands)
            self.assertEqual(expected, chosen)
            self.assertEqual(chosen, self.manual(rows, commands, accepted, data))
        for broken in ([*first, *final[:-1]], [*first, dict(self.end), dict(self.start), *final],
                       [*first, *codex_pair("first", "c", cwd="/foreign"), *final[2:]]):
            with self.subTest(broken=broken), self.assertRaises(TaskGraphError):
                self.prepare([self.start, *broken, self.end], commands)
            with self.assertRaises(TaskGraphError):
                self.manual([self.start, *broken, self.end], commands, runs, bodies)
        for end in (dict(self.end, payload=dict(type="task_complete", turn_id="other")),
                    codex_event("task_complete", last_agent_message="DELIVERED other")):
            with self.assertRaises(TaskGraphError):
                self.prepare([self.start, *first, *final, end], commands)

    def test_unique_commands_cannot_stitch_distinct_terminal_turns(self):
        commands = ["first", "second"]
        first, second = codex_pair("first", "a"), codex_pair("second", "b")
        runs, bodies, _ = self.prepare([self.start, *first, *second, self.end], commands)
        other_start = dict(self.start, payload=dict(type="task_started", turn_id="earlier"))
        other_end = dict(self.end, payload=dict(type="task_complete", turn_id="earlier", last_agent_message="progress"))
        rows = [other_start, *first, other_end, self.start, *second, self.end]
        for verify in (lambda: select_receipts(rows, commands, terminal=("codex", "DELIVERED", self.marker)),
                       lambda: self.prepare(rows, commands),
                       lambda: self.manual(rows, commands, runs, bodies)):
            with self.assertRaises(TaskGraphError):
                verify()

    def test_single_repeated_command_requires_independent_native_process_evidence(self):
        def proved(cid, pid):
            launch, result = codex_pair("check", cid)
            starting = dict(type="CommandExecution", id="process-" + pid, process_id=pid,
                            status="in_progress", exit_code=None)
            complete = dict(starting, status="completed", exit_code=0)
            return [launch, codex_event("item_started", item=starting),
                    codex_event("item_completed", item=complete), result]
        first, final = proved("one", "12"), proved("two", "34")
        events = [self.start, *first, *final, self.end]
        runs, bodies, ids = self.prepare(events, ["check"])
        self.assertEqual(frozenset({"two"}), ids)
        self.assertEqual(ids, self.manual(events, ["check"], runs, bodies))
        # 前台开始在输出之前且最终完成唯一归属本次调用。只要完整收齐，
        # 原生完成晚于工具输出不会使独立性失效，旧组和最终组采用同一证明。
        late_first = [*first[:2], first[3], first[2]]
        late_final = [*final[:2], final[3], final[2]]
        for old in (first, late_first):
            for current in (final, late_final):
                reordered = [self.start, *old, *current, self.end]
                _, _, selected = self.prepare(reordered, ["check"])
                self.assertEqual(ids, selected)
                self.assertEqual(ids, self.manual(reordered, ["check"], runs, bodies))
        for ok in ([self.start, *codex_pair("check", "one"), *codex_pair("check", "two"), self.end],
                   [self.start, *first[:2], first[3], final[0], first[2], *final[1:], self.end],
                   [self.start, *first, final[0], final[3], final[1], final[2], self.end],
                   [self.start, *first, final[0], final[3], final[2], self.end]):
            self.assertEqual(ids, self.prepare(ok, ["check"])[2])
        for invalid in ([self.start, *first, *codex_pair("check", "two", code=1), self.end],
                        [self.start, *first, final[0], self.end]):
            with self.assertRaises(TaskGraphError):
                self.prepare(invalid, ["check"])
            with self.assertRaises(TaskGraphError):
                self.manual(invalid, ["check"], runs, bodies)

    def test_single_repeated_command_with_completion_only_execution(self):
        def proved(cid, pid, *, started=False):
            launch, result = codex_pair("check", cid)
            complete = dict(type="CommandExecution", id="execution-" + cid, process_id=pid,
                            status="completed", exit_code=0)
            start = [codex_event("item_started", item=dict(complete, status="in_progress", exit_code=None))] if started else []
            return [launch, *start, codex_event("item_completed", item=complete), result]

        for second_pid in ("42", "43"):
            for first_started, second_started in ((False, False), (True, False), (False, True)):
                with self.subTest(second_pid=second_pid, starts=(first_started, second_started)):
                    first = proved("one", "42", started=first_started)
                    final = proved("two", second_pid, started=second_started)
                    events = [self.start, *first, *final, self.end]
                    runs, bodies, ids = self.prepare(events, ["check"])
                    self.assertEqual(frozenset({"two"}), ids)
                    self.assertEqual(ids, self.manual(events, ["check"], runs, bodies))
                    earlier_runs, earlier_bodies, _ = self.prepare([self.start, *first, self.end], ["check"])
                    with self.assertRaises(TaskGraphError):
                        self.manual(events, ["check"], earlier_runs, earlier_bodies)

    def test_single_repeated_completion_only_command_rejects_unverified_groups(self):
        first_call, first_result = codex_pair("check", "one")
        final_call, final_result = codex_pair("check", "two")
        first_item = dict(type="CommandExecution", id="execution-one", process_id="42",
                          status="completed", exit_code=0)
        final_item = dict(first_item, id="execution-two", process_id="43")
        first_exit = codex_event("item_completed", item=first_item)
        final_exit = codex_event("item_completed", item=final_item)
        first = [first_call, first_exit, first_result]
        final = [final_call, final_exit, final_result]
        earlier_start = dict(self.start, payload=dict(type="task_started", turn_id="earlier"))
        earlier_exit = dict(first_exit, payload=dict(first_exit["payload"], turn_id="earlier"))
        earlier_end = dict(self.end, payload=dict(type="task_complete", turn_id="earlier", last_agent_message="progress"))
        duplicate = codex_event("item_completed", item=dict(final_item, id=first_item["id"]))
        conflict = codex_event("item_completed", item=dict(final_item, status="failed", exit_code=1))
        runs, bodies, _ = self.prepare([self.start, *final, self.end], ["check"])
        invalid = {
            "no native completion": [self.start, first_call, first_result, final_call, final_result, self.end],
            "overlapping same signatures": [self.start, first_call, final_call, first_exit, final_exit,
                                            first_result, final_result, self.end],
            "duplicate execution ID": [self.start, *first, final_call, duplicate, final_result, self.end],
            "conflicting exit code": [self.start, *first, final_call, conflict, final_result, self.end],
            "different turns": [earlier_start, first_call, earlier_exit, first_result, earlier_end,
                                self.start, *final, self.end],
            "completion after result": [self.start, *first, final_call, final_result, final_exit, self.end],
        }
        # A complete foreground pair is itself evidence. Only contradictory exits
        # for the selected command or an explicit cross-turn claim veto it.
        for reason, events in invalid.items():
            with self.subTest(reason=reason):
                if reason not in {"different turns", "conflicting exit code"}:
                    self.assertEqual({"two"}, self.manual(events, ["check"], runs, bodies))
                    continue
                with self.assertRaises(TaskGraphError):
                    self.prepare(events, ["check"])
                with self.assertRaises(TaskGraphError):
                    self.manual(events, ["check"], runs, bodies)

    def test_claude_groups_require_linked_native_actor_and_terminal(self):
        base = dict(agentId="child", sessionId="owner", isSidechain=True, cwd=str(self.root))
        def pair(command, cid):
            return [dict(base, type="assistant", uuid=cid + "-call",
                         message=dict(role="assistant", stop_reason="tool_use",
                                      content=[dict(type="tool_use", name="Bash", id=cid, input=dict(command=command))])),
                    dict(base, type="user", uuid=cid + "-result", parentUuid=cid + "-call",
                         message=dict(role="user", content=[dict(type="tool_result", tool_use_id=cid,
                                                               is_error=False, content="result")]))]
        final = dict(base, type="assistant", uuid="last", message=dict(role="assistant", stop_reason="end_turn",
                     content=[dict(type="text", text="DELIVERED " + self.marker)]))
        commands = ["first", "second"]
        events = [*pair("first", "a"), *pair("second", "b"), *pair("first", "c"), *pair("second", "d"), final]
        runs, bodies, ids = self.prepare(events, commands, host="claude")
        self.assertEqual(frozenset({"c", "d"}), ids)
        self.assertEqual(ids, self.manual(events, commands, runs, bodies, host="claude"))
        unique = [*pair("first", "a"), *pair("second", "b")]
        self.prepare([*unique, final], commands, host="claude")
        prior = dict(final, uuid="prior", message=dict(final["message"], content=[dict(type="text", text="progress")]))
        with self.assertRaises(TaskGraphError):
            self.prepare([*unique[:2], prior, *unique[2:], final], commands, host="claude")
        # 同一原生回复分开投影的思考块仍属于最终回合。
        final = dict(final, message=dict(final["message"], id="response"))
        thinking = dict(final, uuid="thinking", message=dict(final["message"], content=[dict(type="thinking")]))
        self.prepare([*unique, thinking, final], commands, host="claude")
        for bad in (dict(events[-2], parentUuid="foreign"), dict(events[-2], agentId="other"),
                    dict(events[-2], sessionId="other"), dict(events[-2], toolUseResult=dict(backgroundTaskId="live"))):
            with self.assertRaises(TaskGraphError):
                self.prepare([*events[:-2], bad, final], commands, host="claude")
