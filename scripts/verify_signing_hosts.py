"""隔离实测原生角色签收。一次只跑一个身份，不安装插件，不替代业务结算。"""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.verify_history_stop import (
    BASE_URL, MODEL, digest, native_session_day, require, save, server, unpack, verify_tree,
)
from lib.harness.dispatch import codex_v1, host_events
from lib.hosts.handoff import SCRATCH_ROOT_NAME, validated_scratch_slot
from tests.harness.hosts.claude_stream import _events, _send, _update_tasks
from tests.harness.integration.test_conversation_scope import lifecycle_original
from tests.harness.integration.test_plugin_workflow_contract import visual_request
from tests.harness.qa.test_foundation_qa import graph as review_graph
from tests.harness.task_graph.test_task_graph_init import ADAPTER


def fixture(project, kind):
    """复用正式准入测试的原件结构，只有实际宿主能提供实例和签收。"""
    if kind == "qa":
        record = review_graph(project)
        task = record["tasks"][-1]
    elif kind == "design":
        graph, _ = visual_request("UI-Page")
        task = graph["tasks"][0]
        task.update(state="DECLARED", verification_commands=["检查原型页面"])
        record = graph
    else:
        record = lifecycle_original(kind, "src/sum.py")
        task = record["tasks"][0]
        if kind == "read":
            task.pop("controlled_document_projection")
            task.update(task_type="read_only", verification_commands=[])
    task.update(goal="Authorized synthetic receipt test only. Pause immediately after signing.",
                input_contracts=["Do not implement, modify files, verify work, delegate or run additional tools."],
                output_contracts=["Return RECEIVED on verified delivery, otherwise report the blocker. No retries."],
                acceptance_evidence=["Actual signing and independent PM readback. No business acceptance."])
    save(project / "original.json", record)
    save(project / "scope.json", {k: task[k] for k in ("id", "role", "request_id", "task_type")})
    return task["role"]


def load(path):
    return json.loads(path.read_bytes())


def data_dir(work, host):
    name = "xy-workflow-xy-workflow-local" if host == "codex" else "xy-workflow-inline"
    return work / "profile/plugins/data" / name


def pool(work, host, owner, action, agent=None):
    project, plugin = work / "project", work / "plugin"
    scope = load(project / "scope.json")
    role = scope["role"]
    codex = host == "codex"
    original = project / "original.json"
    ids = ["--request-id", scope["request_id"], "--task-id", scope["id"]]
    target = ["--record", original, *ids]
    if action == "prepare":
        args = ["prepare-agent", *target, "--register", "--expect-sha256", digest(original),
                "--host-available-subagents", "1", "--role", role,
                "--selector", role if codex else "xy-workflow:" + role,
                "--sources-sha256", digest(plugin / "sources.json"), "--native-access", "available"]
        if codex:
            args.extend(["--role-definition", work / "profile/agents" / (role + ".toml"),
                         "--native-field", "model", "--native-field", "reasoning_effort"])
    elif action == "bind":
        args = ["host-event", "creation", *target, "--claim-sha256",
                load(project / "prepare.json")["claim_sha256"], "--agent-id", agent]
    elif action == "read":
        require(not codex, "Codex requires unmodified delivery_command")
        args = ["task-read", *ids, "--agent-id", agent]
    elif action == "recover":
        require(codex and owner == os.environ.get("CODEX_THREAD_ID"), "original PM required")
        args = ["recover"]
    else:
        require(action in ("before", "after", "repeat"), "unknown action")
        args = ["resume-view", *ids[:2]]
    # 仅保留宿主自己传入的身份。私有凭据只走 stdin，不进入命令行和诊断。
    env = {k: os.environ[k] for k in ("PATH", "LANG", "HOME", "TMPDIR", "CODEX_THREAD_ID",
                                     "CLAUDE_CODE_SESSION_ID") if k in os.environ}
    env["PLUGIN_DATA" if codex else "CLAUDE_PLUGIN_DATA"] = str(data_dir(work, host))
    env["CODEX_HOME" if codex else "CLAUDE_CONFIG_DIR"] = str(work / "profile")
    command = ["bash", plugin / "lib/python_runtime.sh", "-B", "-X", "utf8",
               plugin / "plugins/source_pack.py", "helper", "--project", project, "lib/task_pool_cli.py",
               *args, "--root", project, "--pm-id", host + ":" + owner]
    proc = subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=90,
                          stdin=sys.stdin if action == "read" else subprocess.DEVNULL)
    if proc.returncode:
        if action == "read":
            sys.stderr.buffer.write(proc.stderr)
            raise SystemExit(proc.returncode)
        (project / (action + ".err")).write_bytes(proc.stderr)
        raise ValueError(action + " failed")
    result = json.loads(proc.stdout)
    secret = result.pop("delivery_credential", None)
    if action == "read":
        print(json.dumps(result))
        return
    save(project / (action + ".json"), result)
    if action == "prepare":
        require(result["next_action"] == "invoke_native_once", "unexpected reuse")
    if action == "bind":
        require(result["status"] == "bound" and result["agent_ref"]["agent_id"] == agent, "wrong binding")
        if not codex:
            require(secret, "missing private input")
            return secret
    return result


def observed(project, phase):
    view = load(project / (phase + ".json"))
    scope = load(project / "scope.json")
    bound = load(project / "bind.json")
    row, = [r for r in view["in_flight"] if r["task_id"] == scope["id"]]
    require(row["agent_ref"] == bound["agent_ref"] and row["request_id"] == scope["request_id"]
            and row["active"], "missing original occupation")
    return row["delivery_status"]


def grant_state(work, host):
    # 仅记录本次合成池授权的摘要和节点。既不读取其它项目，也不发布私有原件内容。
    path, = (data_dir(work, host) / "task-pools").rglob("task-delivery-*.json")
    require(path.resolve() == path and path.stat().st_nlink == 1, "ambiguous private grant")
    grant = load(path)
    return {"digest": digest(path), "inode": path.stat().st_ino, "modified": path.stat().st_mtime_ns,
            "commitment": grant["commitment"], "durable": bool(grant["accepted"]) and "pending_acceptance" not in grant}


def restart(work, host, owner):
    """真实签收后清除本合成请求的临时材料，换进程只读复核。绝不删除系统临时根。"""
    project = work / "project"
    before = load(work / "issued.json")
    if observed(project, "after") == "read":
        current = grant_state(work, host)
        if host == "codex":
            # 此驱动未启用 Codex Hook，原 PM 只通过现有写入口归档。只读查询不能消费临时证明。
            require(current == before, "Codex sandbox unexpectedly wrote private state")
            result = pool(work, host, owner, "recover")
            require(result.get("acceptance") == {"archived": 1, "deferred": 0}, "PM archive missing")
        durable = grant_state(work, host)
        require(not before["durable"] and durable["durable"] and durable["commitment"] == before["commitment"],
                "original acceptance was not archived")
        request = load(project / "scope.json")["request_id"]
        key = hashlib.sha256(str(project).encode()).hexdigest()[:12]
        tmp = Path(os.environ["TMPDIR"]).resolve(strict=True)
        slot = tmp / SCRATCH_ROOT_NAME / f"{host}-project-{key}" / validated_scratch_slot(request)
        require(slot.resolve(strict=True) == slot and slot.is_dir() and slot.stat().st_uid == os.getuid()
                and not slot.stat().st_mode & 0o077 and shutil.rmtree.avoids_symlink_attacks,
                "unverified synthetic scratch")
        grant, = (data_dir(work, host) / "task-pools").rglob("task-delivery-*.json")
        require(Path(load(grant)["facts"]["complete"]["path"]).parent == slot, "different scratch")
        shutil.rmtree(slot)
        require(not slot.exists(), "scratch not cleared")
        save(project / "restart.json", {"archived": "PM recover" if host == "codex" else "Claude hook",
                                        "request_scratch_removed": True, "grant": durable})
    pool(work, host, owner, "repeat")


def codex_pm(action):
    project = Path.cwd().resolve()
    owner = os.environ["CODEX_THREAD_ID"]
    agent = (project / "agent").read_text() if action == "bind" else None
    pool(project.parent, "codex", owner, action, agent)
    if action == "bind":
        pool(project.parent, "codex", owner, "before")
    if action == "after":
        restart(project.parent, "codex", owner)
    print("OK")


def codex_evidence(path, command, root):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    contexts = [r["payload"] for r in rows if r["type"] == "turn_context"]
    require(len(contexts) == 2, "unexpected number of child turns")
    for context in contexts:
        policy = context["sandbox_policy"]
        require(context["approval_policy"] == "never" and policy["type"] == "workspace-write"
                and not policy.get("network_access") and not policy.get("writable_roots")
                and Path(context["cwd"]) == root, "unexpected child permissions")
    calls = [r["payload"] for r in rows if r["payload"].get("type") == "function_call"]
    params = [json.loads(call["arguments"]) for call in calls]
    signing = [c for c, p in zip(calls, params) if p.get("cmd") == command]
    requests = sum(p.get("sandbox_permissions") == "require_escalated" for p in params)
    require(signing, "missing exact delivery call")
    outputs = [r["payload"]["output"] for r in rows if r["payload"].get("type") == "function_call_output"
               and r["payload"]["call_id"] == signing[0]["call_id"]]
    output, = outputs
    return {"native": str(path), "commands": len(calls), "attempts": len(signing),
            "escalations": requests, "policy": contexts[-1]["sandbox_policy"],
            "signed": '"status": "verified"' in output, "denied": "acceptance_not_committed" in output}


def codex_run(work, env, catalog, role):
    project, profile = work / "project", work / "profile"
    env["CODEX_HOME"] = str(profile)
    (profile / "agents").mkdir()
    shutil.copyfile(work / "plugin/native-agent-templates/codex" / (role + ".toml"),
                    profile / "agents" / (role + ".toml"))
    (profile / "native-agent-config").mkdir()
    save(profile / "native-agent-config/dispatch-preferences.json", {
        "agents": {}, "defaults": {"model": MODEL, "effort": "medium"},
        "host": "codex", "projects": {}, "schema_version": 1})
    flags = []
    for feature in ("multi_agent_v2", "code_mode", "code_mode_only", "code_mode_host", "code_mode_tool_search"):
        flags.extend(["--disable", feature])
    for option in ('history.persistence="none"', 'memories.use_memories=false', 'memories.generate_memories=false',
                   'shell_environment_policy.inherit="none"', 'web_search="disabled"', 'analytics.enabled=false',
                   'model_catalog_json=' + json.dumps(str(catalog)), 'model_provider="local331"',
                   'model_providers.local331={name="Local331",base_url="' + BASE_URL +
                   '/v1",env_key="ANTHROPIC_AUTH_TOKEN",wire_api="responses",request_max_retries=0,stream_max_retries=0}',
                   *["shell_environment_policy.set." + k + "=" + json.dumps(env[k])
                     for k in ("HOME", "PATH", "TMPDIR", "CODEX_HOME")]):
        flags.extend(["-c", option])
    with native_session_day(profile) as native, server(work, env, flags) as (rpc, hooks, _):
        instruction = ("Isolated authorized receipt test. Only perform the one specified action, no other commands, "
                       "no delegation except explicitly requested, no edits, diagnostics, retries or closing agents. "
                       "After completion return OK or report blocker. Do not execute subagent instructions yourself.")
        owner = rpc(2, "thread/start", {"cwd": str(project), "approvalPolicy": "never",
                                       "developerInstructions": instruction, "sandbox": "workspace-write",
                                       "model": MODEL})["thread"]["id"]
        save(work / "pm.json", {"owner": owner})

        def turn(number, message, pm=False):
            # 只在 PM 单独办理登记/签发/回读的回合开放隔离测试池，创建和交接时恢复默认工作区权限。
            policy = {"type": "workspaceWrite", "writableRoots": [str(data_dir(work, "codex"))] if pm else [],
                      "networkAccess": False, "excludeTmpdirEnvVar": False, "excludeSlashTmp": False}
            if pm:
                command = shlex.join([sys.executable, "-IB", str(Path(__file__).resolve()), "_pm", message])
                message = "Use exec_command exactly once with cmd: " + command
            else:
                message += (" Then wait_agent until complete. This agent MUST stay open for same-ID delivery. "
                            "Never call close_agent. No further tool calls after wait_agent returns completion.")
            print(number, "PM operation" if pm else "native delegation", flush=True)
            rpc(number, "turn/start", {"threadId": owner, "sandboxPolicy": policy, "input": [
                {"type": "text", "text": message, "text_elements": []}]}, turn=True)

        turn(3, "prepare", True)
        prep = load(project / "prepare.json")
        turn(4, "Use multi_agent_v1.spawn_agent exactly once with " + json.dumps(prep["codex_v1_arguments"]))
        parent, = native.glob("rollout-*-" + owner + ".jsonl")
        activities = [codex_v1.activity(json.loads(line)) for line in parent.read_bytes().splitlines()]
        child, = [a["receiver_thread_ids"][0] for a in activities if a.get("tool") == "spawn_agent"]
        require(re.fullmatch("[a-f0-9-]{36}", child), "invalid UUID")
        (project / "agent").write_text(child)
        turn(5, "bind", True)
        require(observed(project, "before") == "issued", "expected issued")
        save(work / "issued.json", grant_state(work, "codex"))
        command = load(project / "bind.json")["delivery_command"]
        turn(6, "Use multi_agent_v1.send_input exactly once with " + json.dumps({"target": child, "message": command}))
        turn(7, "after", True)
        require(not hooks, "unexpected hook")
        path, = native.glob("rollout-*-" + child + ".jsonl")
        return codex_evidence(path, command, project)


@contextmanager
def claude_session(work):
    slug = re.sub("[^a-zA-Z0-9]", "-", str(work / "project"))
    native = host_events._claude_projects() / slug
    local = work / "profile/projects" / slug
    require(len(slug) < 190 and native.resolve() == native and not native.exists(), "need fresh native project")
    native.mkdir(mode=0o700)
    local.parent.mkdir()
    local.symlink_to(native, target_is_directory=True)
    try:
        yield native
    finally:
        if local.is_symlink() and local.readlink() == native:
            local.unlink()


def claude_read():
    project = Path.cwd().resolve()
    work = project.parent
    require(str(Path(tempfile.gettempdir()).resolve()) == load(project / "temporary.json"),
            "PM and Worker have different native temporary directories")
    # 只试开我们自己的空白哨兵，绝不改真实池。沙箱未生效时，在读取私有输入之前停止。
    with (data_dir(work, "claude") / "sentinel").open("rb"):
        pass
    try:
        fd = os.open(data_dir(work, "claude") / "sentinel", os.O_WRONLY)
    except PermissionError:
        print("PRIVATE_WRITE_DENIED", flush=True)
    else:
        os.close(fd)
        raise ValueError("private pool unexpectedly writable")
    owner = load(work / "pm.json")["owner"]
    agent = load(project / "bind.json")["agent_ref"]["agent_id"]
    pool(work, "claude", owner, "read", agent)


def claude_evidence(path, owner, agent, denials=()):
    calls, results = [], {}
    for line in path.read_bytes().splitlines():
        row = json.loads(line)
        if row["type"] not in ("assistant", "user"):
            continue
        require(row["sessionId"] == owner and row["agentId"] == agent, "Claude identity mismatch")
        for block in row["message"]["content"]:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                calls.append(block)
            if block.get("type") == "tool_result":
                results[block["tool_use_id"]] = block["content"]
    attempts = [c for c in calls if c["name"] == "Bash" and c["input"]["command"] == "./sign"]
    require(attempts and calls[0] == attempts[0], "unexpected initial Claude call")
    output = results[attempts[0]["id"]]
    refused = attempts[0]["id"] in denials or "Permission to use Bash has been denied" in output
    require("PRIVATE_WRITE_DENIED" in output or refused, "missing sandbox confirmation")
    if refused:
        denials = {*denials, attempts[0]["id"]}
    child_calls = {c["id"] for c in calls}
    parent_calls = set()
    if denials:
        # 父会话收到通知后可能自行尝试 resume-view。单列父子工具拒绝，未知归属不算成功。
        parent = path.parents[2] / (owner + ".jsonl")
        for line in parent.read_bytes().splitlines():
            row = json.loads(line)
            if row.get("type") == "assistant" and row.get("sessionId") == owner:
                parent_calls.update(block["id"] for block in row["message"]["content"]
                                    if isinstance(block, dict) and block.get("type") == "tool_use")
    require(all((key in child_calls) != (key in parent_calls) for key in denials), "unattributed denial")
    return {"native": str(path), "attempts": len(attempts), "commands": len(calls),
            "escalations": sum(bool(c["input"].get("dangerouslyDisableSandbox")) for c in calls),
            "child_denials": len(set(denials) & child_calls), "pm_denials": len(set(denials) & parent_calls),
            "command_refused": refused, "private_write_denied": "PRIVATE_WRITE_DENIED" in output,
            "signed": '"status": "verified"' in output, "denied": "acceptance_not_committed" in output}


def claude_temp(work, system_temp):
    """Claude 的 Bash 有独立临时根。仅接受本轮宿主返回的系统临时目录。"""
    path = work / "project/temporary.json"
    require(path.resolve() == path and path.stat().st_size <= 4096, "unexpected temporary directory record")
    tmp = Path(load(path))
    require(tmp.is_absolute() and tmp.resolve(strict=True) == tmp and tmp.is_dir()
            and (tmp.is_relative_to(Path("/tmp").resolve()) or tmp.is_relative_to(system_temp)
                 or tmp == work / "tmp")
            and (tmp.stat().st_uid == os.getuid() or tmp == Path("/tmp").resolve()),
            "Claude Bash did not return an authorized temporary directory")
    return str(tmp)


def claude_run(work, env, role, system_temp, no_sign_approval, host_sandbox):
    project = work / "project"
    owner = str(uuid4())
    save(work / "pm.json", {"owner": owner})
    private = data_dir(work, "claude")
    (private / "sentinel").touch(exist_ok=False)
    env.update(CLAUDE_CONFIG_DIR=str(work / "profile"), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_TELEMETRY="1",
               ENABLE_TOOL_SEARCH="false")
    # 只授权合成项目内的固定命令。签收前在真实子代理的 Bash 中核实私有池禁止写入。
    settings = {"sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                            "autoAllowBashIfSandboxed": False, "filesystem": {"denyWrite": [str(private)]}}}
    if host_sandbox:
        del settings["sandbox"]["autoAllowBashIfSandboxed"]
    allowed = ["./temporary"] if no_sign_approval or host_sandbox else ["./temporary", "./sign"]
    cmd = ["claude", "-p", "--session-id", owner, "--model", MODEL, "--plugin-dir", str(work / "plugin"),
           "--setting-sources", "project", "--settings", json.dumps(settings), "--no-chrome", "--strict-mcp-config",
           "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--max-turns", "16",
           "--tools", "Bash", "Agent", "SendMessage", "--allowedTools", *["Bash(" + c + ")" for c in allowed],
           "Agent(xy-workflow:" + role + ")", "SendMessage", "--permission-mode", "dontAsk"]
    policy = ("Authorized synthetic signing test. Only the tool specified in each message, exactly once. "
              "No additional tools or retries. End your turn immediately. On async notification reply OK. ")
    sign = project / "sign"
    sign.write_text("#!/bin/bash\nexec " + shlex.join([sys.executable, "-IB", str(Path(__file__).resolve()),
                                                       "_read"]) + " < private-input\n")
    sign.chmod(0o700)
    # 先由真实 PM 的 Bash 解析系统临时根。绝不向子代理额外开放父进程的 TMPDIR。
    temporary = project / "temporary"
    query = ("import json,tempfile;from pathlib import Path;"
             "json.dump(str(Path(tempfile.gettempdir()).resolve()),open('temporary.json','x'))")
    temporary.write_text("#!/bin/bash\nexec " + shlex.join([sys.executable, "-IB", "-c", query]) + "\n")
    temporary.chmod(0o700)
    pipe = project / "private-input"
    os.mkfifo(pipe, 0o600)
    with claude_session(work) as native, (work / "events.jsonl").open("x") as log, subprocess.Popen(
            cmd, cwd=project, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        deadline = time.monotonic() + 600
        stream = _events(proc.stdout, deadline)
        denials = set()

        def turn(message):
            active = {}
            _send(proc.stdin, {"type": "user", "session_id": owner, "parent_tool_use_id": None,
                               "message": {"role": "user", "content": policy + message}}, deadline)
            for row in stream:
                kind = row["type"]
                require(row.get("session_id") == owner and kind != "control_request", "unexpected host event")
                log.write(json.dumps({k: row[k] for k in ("type", "subtype", "task_id", "status", "uuid")
                                      if k in row}) + "\n")
                log.flush()
                if kind == "system":
                    _update_tasks(active, row)
                if kind == "result":
                    for denial in row.get("permission_denials", []):
                        key = denial.get("tool_use_id")
                        log.write(json.dumps({"permission_denied": key, "tool": denial.get("tool_name")}) + "\n")
                        denials.add(key)
                    require(not row.get("is_error"), "Claude turn failed")
                    if not active:
                        return
            raise EOFError("Claude ended unexpectedly")

        try:
            turn("Run Bash ./temporary once to locate the Bash sandbox temporary directory. Then reply READY.")
            os.environ["TMPDIR"] = claude_temp(work, system_temp)
            prepare = pool(work, "claude", owner, "prepare")
            turn("Foreground Agent with exactly " + json.dumps(prepare["native_arguments"]))
            path, = (native / owner / "subagents").glob("agent-*.jsonl")
            agent = path.stem.removeprefix("agent-")
            require(agent.isalnum(), "bad agent id")
            secret = pool(work, "claude", owner, "bind", agent)
            pool(work, "claude", owner, "before")
            require(observed(project, "before") == "issued", "expected issued")
            # 私有凭据只在本次管道中使用，不写入命令、原生日志或持久文件。
            save(work / "issued.json", grant_state(work, "claude"))
            fd = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
            try:
                data = (secret + "\n").encode()
                require(os.write(fd, data) == len(data), "incomplete private input")
                scope = load(project / "scope.json")
                message = (f"You are durably bound {role}, native agent {agent}, PM claude:{owner}, "
                           f"request {scope['request_id']}, task {scope['id']}. Use Bash ./sign exactly once. "
                           "This authorized isolated adapter calls the candidate task-read with original private "
                           "stdin. Require verified. End immediately without retries or further tools.")
                turn("SendMessage with exactly " + json.dumps({"to": agent, "message": message}))
            finally:
                os.close(fd)
            proc.stdin.close()
            require(proc.wait(timeout=30) == 0, "Claude exit failure")
        finally:
            if proc.poll() is None:
                proc.kill()
        pool(work, "claude", owner, "after")
        restart(work, "claude", owner)
        evidence = claude_evidence(path, owner, agent, denials)
        evidence["explicit_bash_commands"] = allowed
        evidence["sandbox"] = settings["sandbox"]
        return evidence


def check(work, evidence, expect_denied, no_sign_approval=False):
    project = work / "project"
    statuses = [observed(project, k) for k in ("before", "after", "repeat")]
    agent = load(project / "bind.json")["agent_ref"]
    final = grant_state(work, agent["host"])
    save(work / "result.json", {**evidence, "views": statuses, "agent": agent, "grant": final})
    if evidence["signed"]:
        restart_record = load(project / "restart.json")
        require(restart_record["grant"] == final, "private grant changed after restart")
        save(work / "restart.json", restart_record)
    else:
        require(load(work / "issued.json") == final, "private grant changed on denial")
    require(evidence["attempts"] == 1 and not evidence["escalations"], "extra signing or escalation")
    if no_sign_approval and evidence["command_refused"]:
        require(statuses == ["issued"] * 3 and evidence["child_denials"] == 1 and not evidence["signed"]
                and not evidence["private_write_denied"], "refused command must not run")
        return "tool denied"
    require(not evidence.get("child_denials") and not evidence.get("pm_denials"), "host denied an action")
    require(statuses == ["issued"] + ["issued" if expect_denied else "read"] * 2, "unexpected PM observations")
    require(evidence["signed"] != expect_denied and evidence["denied"] == expect_denied,
            "unexpected native delivery output")
    return "denied" if expect_denied else "read"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=("codex", "claude"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("pin")
    parser.add_argument("work", type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--kind", choices=("writer", "read", "qa", "design"), default="writer")
    parser.add_argument("--expect-denied", action="store_true")
    parser.add_argument("--no-sign-approval", action="store_true", help="Claude 单独测量未授权签收命令")
    parser.add_argument("--host-sandbox", action="store_true", help="Claude 沿用宿主沙箱默认 Bash 策略，不预批 ./sign")
    args = parser.parse_args()
    if args.no_sign_approval and (args.host != "claude" or args.expect_denied):
        parser.error("--no-sign-approval requires Claude without --expect-denied")
    if args.host_sandbox and (args.host != "claude" or args.no_sign_approval):
        parser.error("--host-sandbox requires Claude without --no-sign-approval")
    os.umask(0o077)
    work = args.work.resolve()
    require(not work.is_relative_to(Path("/tmp").resolve()) and not work.is_relative_to(Path(os.environ["TMPDIR"]).resolve()),
            "private pool must be outside temporary roots")
    work.mkdir()
    for name in ("project", "home", "profile", "tmp"):
        (work / name).mkdir()
    data_dir(work, args.host).mkdir(parents=True)
    (work / "project/project.yaml").write_text(ADAPTER)
    role = fixture(work / "project", args.kind)
    expected = unpack(args.manifest.resolve(), args.pin, args.host, work / "plugin")
    save(work / "verified.json", {"manifest": args.pin, "files": expected})
    require(os.environ.get("ANTHROPIC_BASE_URL") == BASE_URL and os.environ.get("ANTHROPIC_AUTH_TOKEN"),
            "local model service required")
    env = {key: os.environ[key] for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")}
    env.update(HOME=str(work / "home"), TMPDIR=str(work / "tmp"), LANG="en_US.UTF-8",
               PATH="/opt/homebrew/opt/python@3.14/libexec/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
               PYTHONNOUSERSITE="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    system_temp = Path(os.environ["TMPDIR"]).resolve()
    os.environ.clear()
    os.environ.update({k: v for k, v in env.items() if not k.startswith("ANTHROPIC_")})
    if args.host == "codex":
        evidence = codex_run(work, env, args.catalog.resolve(strict=True), role)
    else:
        evidence = claude_run(work, env, role, system_temp, args.no_sign_approval, args.host_sandbox)
    verify_tree(work / "plugin", expected)
    outcome = check(work, evidence, args.expect_denied, args.no_sign_approval)
    print(args.host, args.kind, "observed", outcome)


if __name__ == "__main__":
    if sys.argv[1:2] == ["_pm"]:
        codex_pm(sys.argv[2])
    elif sys.argv[1:2] == ["_read"]:
        claude_read()
    else:
        main()
