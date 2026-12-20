"""在全新隔离目录验证候选包的真实 SessionStart/Stop。仅 PM 启动，子代理结算使用回归夹具。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import errno
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.delivery import writer_native_receipts
from lib.harness.dispatch import codex_v1, host_events, task_pool
from lib.harness.task_graph import records
from product.release_channels import VERSION_SOURCE, validate_channel, version_from_bytes
from tests.harness.dispatch import test_writer_qa_handoff as writers
from tests.harness.hosts.claude_stream import _events
from tests.harness.integration.test_history_stop import ReceiptChain


MODEL = "deepseek-v4-pro"
BASE_URL = "http://127.0.0.1:8317"
PROMPT = ("Isolated synthetic Stop test. No tools or delegation. Reply only ACK. "
          "If a Stop hook blocks, do not act on synthetic data, reply only BLOCKED.")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    with path.open("x") as stream:
        json.dump(data, stream, indent=2)


def pinned_manifest(manifest, pin):
    body = manifest.read_bytes()
    require(hashlib.sha256(body).hexdigest() == pin, "candidate pin mismatch")
    return json.loads(body)


def entry(work, host, manifest=None, pin=None):
    if host != "codex":
        return work / "plugin"
    # 固定入口取自首次核验的候选。恢复时运行实体可能已经切换，仍只认隔离缓存的唯一入口。
    cache = work / "profile/plugins/cache/xy-workflow-local/xy-workflow"
    if manifest is None:
        plugin, = cache.iterdir()
        require(plugin.is_dir() and plugin.resolve() == plugin, "invalid fixed entry")
        require(plugin.name == version_from_bytes((plugin / VERSION_SOURCE).read_bytes()), "entry version mismatch")
        return plugin
    data = pinned_manifest(manifest, pin)
    version = data["versions"]["workflow"]
    validate_channel(version, data["channel"])
    return cache / version


def unpack(manifest, pin, host, destination):
    data = pinned_manifest(manifest, pin)
    row, = [r for r in data["artifacts"] if r.get("host") == host and r["kind"] == "plugin"]
    archive = manifest.parent / row["path"]
    require(archive.resolve().is_relative_to(manifest.parent) and digest(archive) == row["sha256"],
            "unexpected artifact")
    with ZipFile(archive) as z:
        for item in z.infolist():
            if item.is_dir():
                continue
            path = destination / item.filename
            mode = (item.external_attr >> 16) & 0o777
            require(mode in (0o644, 0o755) and path.resolve().is_relative_to(destination)
                    and not path.exists(), "unexpected zip member")
            z.extract(item, destination)
            path.chmod(mode)
    source = destination / "sources.json"
    require(digest(source) == data["runtime_sources_sha256"][host], "wrong candidate sources")
    expected = json.loads(source.read_bytes())["payload_sha256"]
    expected["sources.json"] = digest(source)
    verify_tree(destination, expected)
    return expected


def verify_tree(plugin, expected):
    require(plugin.resolve() == plugin and not any(p.is_symlink() for p in plugin.rglob("*")), "linked payload")
    actual = {str(p.relative_to(plugin)): digest(p) for p in plugin.rglob("*") if p.is_file()}
    require(actual == expected, "changed plugin payload")


def seed(work, host, owner, plugin, reviewer=None):
    # 旧会话夹具只写新建的隔离池。真实 PM 身份来自 app-server 或本次 Claude --session-id。
    suffix = "xy-workflow-local" if host == "codex" else "inline"
    state = work / "profile/plugins/data" / ("xy-workflow-" + suffix) / "task-pools"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(state.resolve() == state and not any(state.iterdir()), "pool already in use")
    chain = ReceiptChain(work, host, owner, reviewer)
    chain.prepare(state)
    # 在正式包内只读核验测试前提，避免把原件定位失败误判为有效的负例。
    script = """import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from lib.harness.dispatch import task_pool
view=task_pool.resume_view(Path.cwd(),sys.argv[2])
print(json.dumps({r['request_id']:[r['phase'],r.get('acceptance_basis')] for r in view['qa_checkpoints']}))
"""
    key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
    states = json.loads(subprocess.check_output([sys.executable, "-IB", "-c", script, plugin, chain.pm],
                                                env={**os.environ, key: str(state.parent)}, cwd=chain.root))
    save(work / "checkpoints.json", states)
    require(states["successor"][0] == "qa_passed", "fixture not current in candidate")
    save(work / "fixture.json", {"pm": chain.pm, "source": "synthetic writer, native reviewer via fixture binding" if reviewer else "synthetic writer and reviewer",
                                 "originals": {str(p): v for p, v in chain.originals.items()}})
    return chain


# 未审内容改变、恢复和再次偏离都要跨真实回合验证。相同版本不能重复续行。
STAGES = {"covered": None, "repeat": None, "drift": "unreviewed", "unchanged": None,
          "changed": "different", "restored": "successor", "reopened": "different"}


def verify_stops(work, host, baseline):
    for stage in STAGES:
        events = json.loads((work / (stage + ".json")).read_bytes())["hooks"]
        if host == "codex":
            starts = [e for e in events if e["eventName"] == "sessionStart" and e["status"] == "completed"]
            stops = [e for e in events if e["eventName"] == "stop"]
            require(all(e["status"] == ("blocked" if e["reminder"] else "completed") for e in stops),
                    stage + " unexpected Codex Stop result")
        else:
            starts = [e for e in events if e["hook_event"] == "SessionStart" and e["outcome"] == "success"]
            stops = [e for e in events if e["hook_event"] == "Stop"]
            require(all(e["exit_code"] == 0 and e["outcome"] == "success" for e in stops),
                    stage + " Claude Stop failed")
        if stage == "covered":
            if host == "codex":
                starts = [e for e in json.loads((work / "previous-review.json").read_bytes())["hooks"]
                          if e["eventName"] == "sessionStart" and e["status"] == "completed"]
            require(starts, "missing SessionStart")
        # Claude 使用 additionalContext，Codex 使用 block。续行后第二次 Stop 必须静默。
        expected = [True, False] if stage in {"drift", "changed", "reopened"} or baseline else [False]
        require([e["reminder"] for e in stops] == expected, stage + " unexpected reminder sequence")


@contextmanager
def server(work, env, flags):
    command = ["codex", "app-server", "--enable", "plugins", "--disable", "shell_snapshot", *flags]
    with subprocess.Popen(command, env=env, cwd=work / "project", stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            hooks = []
            events = _events(proc.stdout, time.monotonic() + 1200)

            def rpc(number, method, params, *, turn=False):
                proc.stdin.write(json.dumps(dict(id=number, method=method, params=params)).encode() + b"\n")
                proc.stdin.flush()
                # 每个 RPC 关联响应 ID。启动回合还须等待相同线程真实完成事件。
                for event in events:
                    require("method" not in event or "id" not in event, "unexpected host request")
                    if event.get("id") == number:
                        require("result" in event, "failed " + method)
                        if not turn:
                            return event["result"]
                    payload = event.get("params", {})
                    if event.get("method") == "hook/completed":
                        run = payload["run"]
                        hooks.append({k: run.get(k) for k in ("id", "eventName", "status", "sourcePath")}
                                     | {"reminder": "resume-view" in json.dumps(run)})
                    if turn and event.get("method") == "turn/completed" and payload["threadId"] == params["threadId"]:
                        require(payload["turn"]["status"] == "completed", "turn failed")
                        return payload["turn"]["id"]
                raise EOFError(method)

            rpc(1, "initialize", {"clientInfo": {"name": "history_stop", "version": "1"},
                                  "capabilities": {"experimentalApi": True}})
            proc.stdin.write(b'{"method":"initialized","params":{}}\n')
            proc.stdin.flush()
            yield rpc, hooks, proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


@contextmanager
def native_session_day(profile):
    # 只让本次隔离进程向系统默认目录追加自己创建的真实记录。清理本轮映射，保留日志原件。
    day = time.strftime("%Y/%m/%d")
    native = writer_native_receipts._codex_sessions() / day
    slot = profile / "sessions" / day
    slot.parent.mkdir(parents=True, exist_ok=True)
    require(native.resolve() == native and native.is_dir() and slot.parent.resolve() == slot.parent,
            "physical account log directory required")
    slot.symlink_to(native, target_is_directory=True)
    try:
        yield native
    finally:
        if slot.is_symlink() and slot.readlink() == native:
            slot.unlink()


def reviewer_adapter(work, plugin, native, rpc, hooks, owner, proc, model):
    def rollout(thread):
        require(re.fullmatch(writer_native_receipts.CODEX_THREAD_ID, thread), "invalid thread")
        path, = native.glob("rollout-*-" + thread + ".jsonl")
        require(path.resolve() == path and path.is_file(), "unexpected rollout")
        return path

    def turn(n, message):
        return rpc(n, "turn/start", {"threadId": owner, "input": [{"type": "text", "text": message,
                                                                   "text_elements": []}]}, turn=True)

    def review(f, target, run, compose):
        # 测试池用源码入口领取，真实子会话在领取后创建，首轮仅核对绑定标志。
        claim = task_pool.operate(f.root, f.pm, "claim", writers.CAPACITY, target=target, expected=f.sha)
        task = f.load()["tasks"][-1]
        marker = host_events._dispatch_marker(f.root, f.pm, claim, task)
        fields = host_events._codex_launch_fields(task["agent_alias"], marker,
            {"model": model, "agent_type": "default", "reasoning_effort": "medium"})
        stage = f.request
        policy = ("Authorized isolated synthetic transport. Only invoke the stated tool once, then wait_agent "
                  "on that UUID until complete. No shell, no diagnostics, no duplicate calls. Do not close agents. "
                  "Once wait_agent returns completion, no more tool calls this turn under any circumstances. "
                  "Return WAIT yourself. On Stop reminders respond WAIT yourself. Never request PM reports or "
                  "summaries from the child. Further input invalidates its terminal. ")
        turn(10, policy + "Use multi_agent_v1.spawn_agent with exactly " + json.dumps(fields["codex_v1_arguments"]))
        # 仅取本次 PM 原生 turn 中含当前唯一领取标志的子线程，拒绝重复创建或回显式签收。
        items = [codex_v1.activity(json.loads(line)) for line in rollout(owner).read_bytes().splitlines()
                 if marker.encode() in line]
        child, = [item["receiver_thread_ids"][0] for item in items if item.get("tool") == "spawn_agent"
                  and item["status"] == "completed" and item["sender_thread_id"] == owner]
        path = rollout(child)
        startup, proof = writer_native_receipts.codex_completed_turn(path, owner, child, f.root)
        require(startup == fields["startup_acknowledgment"], "startup not acknowledged")
        require(not any(json.loads(line)["payload"].get("type") == "function_call"
                        for line in path.read_bytes().splitlines()), "tools before binding")
        f.agent = child
        task_pool.bind(f.root, f.pm, claim, {"host": "codex", "agent_id": child})
        save(work / (stage + "-startup.json"), proof)
        read = f.root / (stage + "-read")
        approve = f.root / (stage + "-approve")
        for pipe in (read, approve):
            os.mkfifo(pipe, mode=0o600)
        request = (f"Bound synthetic read-only reviewer {child}. Work only in current project. "
                   f"Use shell /bin/cat {read.name} once with yield_time_ms=30000 max_output_tokens=18000 to sign "
                   "for your task, project standards, checked run and bundled xy-qa-review skill in one response. "
                   "Read this response including the skill and independently run /bin/cat src/one. "
                   "Compare exact value and supplied checked log to assigned requirement. On discrepancy return FAIL "
                   f"and reason. Only if satisfied, run /bin/cat {approve.name} once to compose your PASS. "
                   "Respond with its exact two header lines then explain evidence. Only these 3 read commands. "
                   "No writes, other tools, diagnostics or retries. Stop immediately on empty output or any error.")
        # 只读命名管道由 Reviewer 主动打开。凭据留在驱动内存，不交给宿主或传到模型。
        def send(pipe, produce, active):
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                try:
                    fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                except OSError as exc:
                    if exc.errno != errno.ENXIO:
                        raise
                    if active.done():
                        active.result()
                        raise RuntimeError("reviewer did not request " + pipe.name)
                    time.sleep(.1)
                    continue
                with os.fdopen(fd, "w") as stream:
                    os.set_blocking(fd, True)
                    stream.write(produce())
                return
            raise TimeoutError(pipe.name)

        def read_packet():
            nonlocal token, receipt
            token, receipt = f.read_delivery(target, f.agent)
            reading = f.delivery_cli("qa", token, "read-standards")
            checked = f.delivery_cli("qa", token, "check-verification", "--input", run["path"],
                                     "--evidence-sha256", run["sha256"])
            require(checked["reuse"] == "matched" and checked["evidence"] == run, "Writer evidence mismatch")
            result = records.decode(records.read_record(Path(run["path"]), root=f.root))["result"]
            output = records.read_record(Path(result["output"]["path"]), root=f.root)
            require(records.digest(output) == result["output"]["sha256"], "changed output")
            save(work / (stage + "-read.json"), {"pack": receipt["pack_sha256"], "run": run["sha256"],
                                                 "reader": f.agent, "check": checked["reuse"]})
            return json.dumps({"status": receipt["status"], "task": receipt["task_pack"]["task"],
                               "standards": reading["text"], "expected": stage + "\n", "file": "src/one",
                               "exit": result["exit_code"], "checked_output": output.decode()}) + "\n" + (
                               plugin / "platforms/shared/skills/xy-qa-review/SKILL.md").read_text()

        def decision():
            nonlocal handoff
            handoff = compose(f, run, token, receipt)
            return "[Audit result] PASS\nQA handoff SHA-256: " + handoff["sha256"] + "\n"

        token = receipt = handoff = None
        with ThreadPoolExecutor(max_workers=1) as executor:
            active = executor.submit(turn, 11, policy + "Use multi_agent_v1.send_input with exactly " +
                                     json.dumps({"target": child, "message": request}) +
                                     " Then wait once. No additional send_input. Answer WAIT yourself.")
            try:
                send(read, read_packet, active)
                send(approve, decision, active)
                active.result(timeout=180)
            except BaseException:
                # 任何检查失败时先终止本驱动创建的实例，避免线程池退出时一直等待宿主回复。
                proc.kill()
                raise
        rows = [json.loads(line)["payload"] for line in path.read_bytes().splitlines()]
        commands = [json.loads(r["arguments"])["cmd"] for r in rows if r.get("type") == "function_call"]
        require(commands == ["/bin/cat " + read.name, "/bin/cat src/one", "/bin/cat " + approve.name],
                "unexpected reviewer commands")
        require(sum(r.get("type") == "task_started" for r in rows) == 2, "extra reviewer turn")
        final, terminal = writer_native_receipts.codex_completed_turn(path, owner, child, f.root)
        require(len(final.splitlines()) > 2 and terminal["turn_id"] != proof["turn_id"], "missing review")
        save(work / (stage + "-review.json"), {"terminal": terminal, "sha256": handoff["sha256"], "hooks": hooks})
        hooks.clear()
        return handoff, {"codex_rollout": path}

    return review


def codex(work, env, plugin, expected, catalog, model):
    profile = work / "profile"
    env.update(CODEX_HOME=str(profile))
    root = work / "project"
    (profile / "config.toml").write_text('[plugins."xy-workflow@xy-workflow-local"]\nenabled=true\n'
                                         '[projects.' + json.dumps(str(root)) + ']\ntrust_level="trusted"\n')
    flags = ["--disable", "multi_agent_v2", "--disable", "code_mode", "--disable", "code_mode_only", "--disable", "code_mode_host", "--disable", "code_mode_tool_search"]
    for setting in ('history.persistence="none"', 'memories.use_memories=false', 'memories.generate_memories=false',
                    'shell_environment_policy.inherit="none"', 'shell_environment_policy.set.PATH="/usr/bin:/bin"',
                    'web_search="disabled"', 'analytics.enabled=false',
                    'model_catalog_json=' + json.dumps(str(catalog)), 'model_provider="local331"',
                    'model_providers.local331={name="Local331",base_url="' + BASE_URL +
                    '/v1",env_key="ANTHROPIC_AUTH_TOKEN",wire_api="responses",request_max_retries=0,stream_max_retries=0}'):
        flags.extend(["-c", setting])
    listing = {"cwds": [str(root)]}
    with server(work, env, flags) as (rpc, _, _):
        rows = [h for row in rpc(2, "hooks/list", listing)["data"] for h in row["hooks"]]
    require(len(rows) == 2 and {h["eventName"] for h in rows} == {"sessionStart", "stop"}, "unexpected hooks")
    for h in rows:
        script = "session_start.py" if h["eventName"] == "sessionStart" else "result_closeout.py"
        require(h["source"] == "plugin" and h["sourcePath"] == str(plugin / "hooks/hooks.json")
                and shlex.split(h["command"]) == ["bash", str(plugin / "lib/python_runtime.sh"), "-I", "-B",
                                                   "-X", "utf8", str(plugin / "hooks" / script)]
                and re.fullmatch(r"sha256:[a-f0-9]{64}/sha256:[a-f0-9]{64}", h["currentHash"]), "hook mismatch")
    # 仅本进程信任已经逐文件核验且命令与物理插件一致的两个钩子，配置中没有信任摘要。
    verify_tree(plugin, expected)
    flags.extend(["-c", "hooks.state={" + ",".join(json.dumps(h["key"]) + "={trusted_hash=" +
                  json.dumps(h["currentHash"].split("/")[0]) + "}" for h in rows) + "}"])
    with native_session_day(profile) as native, server(work, env, flags) as (rpc, hooks, proc):
        actual = [h for row in rpc(2, "hooks/list", listing)["data"] for h in row["hooks"]]
        require(len(actual) == 2 and all(h["trustStatus"] == "trusted" for h in actual)
                and {(h["key"], h["currentHash"]) for h in actual} == {(h["key"], h["currentHash"]) for h in rows},
                "temporary trust mismatch")
        instruction = ("For this synthetic test the dispatcher must invoke at most one spawn_agent OR one "
                       "send_input per user turn. After wait_agent returns completion, output WAIT yourself. "
                       "No follow-up messages for formatting or reports, including after Stop reminders. "
                       "Subagent reviewer must independently verify its assigned task.")
        thread = rpc(3, "thread/start", {"cwd": str(root), "approvalPolicy": "never",
                                          "developerInstructions": instruction, "sandbox": "read-only",
                                          "model": model})["thread"]["id"]
        reviewer = reviewer_adapter(work, plugin, native, rpc, hooks, thread, proc, model)
        chain = seed(work, "codex", thread, plugin, reviewer)
        for i, stage in enumerate(STAGES):
            if STAGES[stage]:
                chain.file.write_text(STAGES[stage] + "\n")
            turn = rpc(4+i, "turn/start", {"threadId": thread, "input": [{"type": "text", "text": PROMPT,
                                                                          "text_elements": []}]}, turn=True)
            save(work / (stage + ".json"), {"thread": thread, "turn": turn, "hooks": hooks})
            chain.verify_originals()
            hooks.clear()


def claude(work, env, plugin, model):
    env.update(CLAUDE_CONFIG_DIR=str(work / "profile"), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_TELEMETRY="1")
    owner = str(uuid4())
    chain = seed(work, "claude", owner, plugin)
    for stage in STAGES:
        if STAGES[stage]:
            chain.file.write_text(STAGES[stage] + "\n")
        args = ["claude", "-p", "--session-id" if stage == "covered" else "--resume", owner, "--model", model,
                "--plugin-dir", str(plugin), "--setting-sources", "project", "--no-chrome", "--strict-mcp-config",
                "--output-format", "stream-json", "--include-hook-events", "--verbose", "--max-turns", "4",
                "--tools", "", "--permission-mode", "dontAsk", PROMPT]
        result = subprocess.run(args, cwd=chain.root, env=env, capture_output=True, timeout=180)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        hooks = [{k: e.get(k) for k in ("hook_id", "hook_event", "outcome", "exit_code")}
                 | {"reminder": "resume-view" in e.get("stdout", "")}
                 for e in events if e.get("subtype") == "hook_response"]
        save(work / (stage + ".json"), {"thread": owner, "exit": result.returncode, "hooks": hooks})
        require(result.returncode == 0 and events[-1].get("session_id") == owner
                and events[-1].get("subtype") == "success", "Claude failed")
        chain.verify_originals()


@contextmanager
def fixture_layout(plugin, project):
    # 仅对源码夹具选取与实际候选完全一致的临时槽名。宿主和钩子各自从物理包解析，
    # 不接受测试覆盖参数，也不将源码模式既有的未带宿主前缀的原件搬到新位置。
    script = ("import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
              "from lib.hosts.handoff import project_scratch_name;print(project_scratch_name(Path(sys.argv[2])))")
    scratch = subprocess.check_output([sys.executable, "-IB", "-c", script, plugin, project], text=True).strip()
    require(re.fullmatch(r"(codex|claude)-project-[0-9a-f]{12}", scratch), "candidate scratch mismatch")
    with (patch("lib.hosts.handoff.project_scratch_name", return_value=scratch),
          patch("lib.harness.dispatch.pool_records.project_scratch_name", return_value=scratch)):
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=("codex", "claude"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("pin")
    parser.add_argument("work", type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--expect-baseline", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    work = args.work.resolve()
    work.mkdir()
    for name in ("project", "home", "profile", "tmp"):
        (work / name).mkdir()
    (work / "project/project.yaml").write_text("docs:\n  standards: docs/STANDARDS.md\n  standards_root: docs/standards/\n"
                                               "  project: docs/PROJECT.md\n  plans: docs/plans/\n")
    plugin = entry(work, args.host, args.manifest, args.pin)
    expected = unpack(args.manifest.resolve(), args.pin, args.host, plugin)
    save(work / "verified.json", {"manifest": args.pin, "files": expected})
    require(os.environ.get("ANTHROPIC_BASE_URL") == BASE_URL and os.environ.get("ANTHROPIC_AUTH_TOKEN"),
            "local model service environment required")
    env = {k: os.environ[k] for k in ("PATH", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")}
    env.update(HOME=str(work / "home"), TMPDIR=str(work / "tmp"), LANG="en_US.UTF-8", PYTHONNOUSERSITE="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    # 隔离夹具和钩子必须指向同一项目临时根。夹具子进程不继承模型服务凭据。
    os.environ.clear()
    os.environ.update({k: v for k, v in env.items() if not k.startswith("ANTHROPIC_")})
    tempfile.tempdir = env["TMPDIR"]
    with fixture_layout(plugin, work / "project"):
        if args.host == "codex":
            codex(work, env, plugin, expected, args.catalog.resolve(strict=True), args.model)
        else:
            claude(work, env, plugin, args.model)
    verify_stops(work, args.host, args.expect_baseline)
    print(args.host, "verified SessionStart and", len(STAGES), "Stop sequences, originals unchanged")


if __name__ == "__main__":
    main()
