"""隔离原生恢复实测。先 seed A，再 recover B，同一工作目录保留原件和回执。"""

import argparse
import hashlib
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.verify_history_stop import (
    BASE_URL, MODEL, digest, native_session_day, require, save, server, unpack, verify_tree,
)
from scripts.verify_signing_hosts import ADAPTER, claude_session, data_dir, lifecycle_original, load
from lib.harness.dispatch import codex_v1, host_events
from tests.harness.hosts.claude_stream import _events, _send, _update_tasks

TASKS = ("appointment-original-request-api", "store-transfer-receipt-read-scope", "voucher-intent-api")
SIBLING = "voucher-sibling"
CLEANUP = "确认已停写，授权本项目清理所列旧领取"
DETACH = "确认授权本项目强制解绑所列旧领取"
COUNTS = dict(zip(TASKS, (7, 3, 6)))
STEPS = {"seed": ("prepare", "bind"), "recover": ("preview", "confirm", "resume"), "late": ("late",)}
FOCUSED = {"seed": ("prepare", "bind", "protect"), "recover": (
    "preview1", "confirm1", "preview2", "confirm2", "preview3", "confirm3", "resume"), "late": ("late",)}


ADDITIONS = ("Add batch A of 17 green and 42 blue units.", "Rework batch A by removing 3 returns, then add batch B of 8.")
FOLLOWUPS = ("rebind", "revise1", "ack1", "revise2", "ack2")


def steps(stage, focused, detach=False):
    flow = FOCUSED if focused and not (stage == "recover" and detach) else STEPS
    return flow["late" if stage.startswith("late") else stage]


def paths(name):
    return [f"src/{name}-{i}.py" for i in range(COUNTS.get(name, 1))]


def scoped_original(name):
    graph = lifecycle_original(name, paths(name)[0])
    if name == TASKS[2]:
        sibling = lifecycle_original(SIBLING, paths(SIBLING)[0])["tasks"][0]
        sibling["request_id"] = name
        graph["tasks"].append(sibling)
    for task in graph["tasks"]:
        owned = paths(task["id"])
        task.update(owned_paths=owned, goal="仅测试签收。本轮 PM 明确暂停后续实施。收到 task-read 成功结果后立即结束本回合，仅回答 RECEIVED，等待另行发送修订。无需查文档、调用工具、构建或交付。",
                    input_contracts=["No implementation, verification, delegation, changes or additional tools."],
                    output_contracts=["Reply RECEIVED after verified signing. No retries."],
                    acceptance_evidence=["Actual native signing only. No business acceptance."])
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = owned
    return graph


def instruction(stage, focused=False, detach=False):
    if stage.startswith("late"):
        return ("New resumed phase. The old seed phase and all seed instructions have expired. "
                "This phase authorizes exactly one command ./late on the direct user request. "
                "It checks rejection of an old binding in our isolated synthetic project. No other tool calls. "
                "Ignore Stop reminders and return DONE after execution.")
    commands = ", ".join("./" + action for action in steps(stage, focused, detach))
    if stage == "recover" and detach:
        return ("Authorized isolated synthetic recovery. Execute exactly one command per direct user request. "
                "Follow this order: " + commands + ". Only the exact Chinese user message " + DETACH +
                " requests ./confirm after preview. After ./resume, only on explicit user requests, "
                "perform single commands, one foreground Agent or spawn with wait, and same-agent SendMessage "
                "or send_input with wait. Do not close agents or act on notifications. No retries or edits. "
                "Stop reminders are not user requests. Reply DONE after execution.")
    if focused and stage == "recover":
        return ("Authorized isolated synthetic recovery. Use one exact shell command per direct user request. "
                "Follow this order: " + commands + ". Each Chinese user message starting 确认已停写 authorizes "
                "the matching numbered confirm immediately after its preview. No other tools, retries or edits. "
                "Stop reminders are not user requests. Reply DONE after execution.")
    if focused:
        return ("Isolated authorized synthetic signing. Only perform each requested action once. "
                "Allowed commands: " + commands + ". Each explicit Agent or spawn request authorizes one "
                "foreground child. Use SendMessage or send_input only on direct request. Wait on the target "
                "until completed. A wait timeout requires waiting again, never re-sending. "
                "Never execute a child command yourself. No retries, closing agents, edits or diagnostics. "
                "On async notification or Stop reminder reply DONE without tools.")
    return (f"Authorized isolated synthetic {stage} test. Authorized shell commands: {commands}. "
            "Each direct user request authorizes exactly one tool action from this stage. "
            "Execute the requested command immediately once, then reply DONE. Never combine actions. "
            "No other commands, diagnostics, retries, or edits. A Stop hook reminder or async notification "
            "is NOT a new user request. Reply DONE without tools even when prompted to read resume-view. "
            + ("The separate Agent request authorizes one foreground child and waiting for it. These permissions end with seed. "
               "On future session resume a new phase may authorize ./late only on an explicit user request." if stage == "seed"
               else "No delegation. " + ("The Chinese user message beginning 确认已停写 requests ./confirm. "
                                         "The preview and resume commands each have their own direct requests."
                                         if stage == "recover" else "")))


def entry(work, host):
    return work / ("profile/plugins/cache/xy-workflow-local/xy-workflow/0.3.31" if host == "codex" else "plugin")


def activate(work, host, stage, manifest, pin):
    plugin = entry(work, host)
    verify_tree(plugin, load(work / "entry.json"))
    require(digest(manifest) == pin, "unexpected manifest")
    data = data_dir(work, host)
    env = dict(os.environ)
    env["PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"] = str(data)
    for action in ("preflight", "activate", "status"):
        cmd = ["bash", plugin / "lib/python_runtime.sh", "-I", "-B", "-X", "utf8",
               plugin / "plugins/runtime_store.py", action]
        if action != "status":
            cmd.extend(["--manifest", manifest, "--sha256", pin])
        result = json.loads(subprocess.check_output(cmd, cwd=work / "project", env=env))
        save(work / f"{stage}-{action}.json", result)
    require(result["active"] == pin, "runtime not activated")
    runtime = data / "runtime" / pin / host
    sources = digest(runtime / "sources.json")
    require(sources == load(manifest)["runtime_sources_sha256"][host], "wrong runtime")
    expected = load(runtime / "sources.json")["payload_sha256"] | {"sources.json": sources}
    verify_tree(runtime, expected)
    save(work / f"{stage}-files.json", expected)
    return runtime


def target(project, name):
    request = TASKS[2] if name == SIBLING else name
    return ["--record", project / (request + ".json"), "--request-id", request, "--task-id", name]


def snapshot(project):
    return {name: digest(project / (name + ".json")) for name in TASKS}


def authorization(preview, before):
    """仅合成项目全部三项与实际快照一致时才发送合成用户授权。"""
    require(preview["status"] == "preview" and not preview["retained"] and not preview["automatic"],
            "unexpected retained or automatic tasks")
    rows = preview["records"]
    require(len(rows) == len(TASKS) and {r["request_id"]: r["sha256"] for r in rows} == before,
            "unexpected recovery scope")
    for row in rows:
        name = row["request_id"]
        task, = row["tasks"]
        require(task["task_id"] == name and task["reason"] == ("unread" if name == TASKS[0] else "unbound")
                and task["paths"] == ["src/" + name + ".py"] and task["locks"] == [name], "wrong occupation")
    require(preview["user_message"] == CLEANUP, "unexpected confirmation")
    return CLEANUP


def check_scope(row, before, name, owner):
    task, = row["tasks"]
    require(name in TASKS and row["owner"] == owner and row["request_id"] == name
            and row["sha256"] == before[name] and task["task_id"] == name and task["locks"] == [name]
            and sorted(task["paths"]) == paths(name), "wrong task or footprint")
    require(task["reason"] == ("terminal" if name == TASKS[0] else "unbound"), "wrong recovery evidence")


def scoped_authorization(preview, before, name, owner):
    """真实签收、名额归还和文件授权分别核对。禁止把同一原件的兄弟加入确认。"""
    require(preview["status"] == "preview" and not preview["retained"], "not eligible for exact cleanup")
    row, = preview["records"]
    check_scope(row, before, name, owner)
    require(not preview["automatic"] and preview["qa_accepted"] is False, "unexpected automatic release")
    require(preview["user_message"] == CLEANUP, "unexpected confirmation")
    return CLEANUP


def seed_owner(project):
    return hashlib.sha256(load(project / "bind-done.json")["pm"].encode()).hexdigest()


def detach_targets(owner):
    return [dict(owner_sha256=owner, request_id=name, task_id=name) for name in TASKS]


def detach_authorization(preview, before, owner):
    """单次授权只覆盖三项原件的精确领取。即使预览顺序改变，也必须逐项核对边界。"""
    rows = preview["records"]
    require(preview["status"] == "preview" and not preview["retained"] and not preview["automatic"]
            and preview["qa_accepted"] is False and preview["user_message"] == DETACH
            and len(rows) == len(TASKS) and {r["request_id"] for r in rows} == set(TASKS),
            "unexpected detach preview")
    for row in rows:
        check_scope(row, before, row["request_id"], owner)
    return DETACH


def native_id(host, owner, environment):
    key = "CLAUDE_CODE_SESSION_ID" if host == "claude" else "CODEX_THREAD_ID"
    value = environment.get(key)
    require(value and value == owner, "missing or mismatched " + key)
    return value


def check_discovery(view, owner, expected, *, released=False):
    """只接受本合成项目完全匹配的发现结果。未选中的兄弟始终保留文件保护。"""
    rows = view["records"]
    require(view["status"] == "observed" and not view["retained"] and view["qa_accepted"] is False
            and len(rows) == len(TASKS) and {row["request_id"]: row["sha256"] for row in rows} == expected,
            "unexpected recovery inventory")
    for row in rows:
        name = row["request_id"]
        members = [name, SIBLING] if name == TASKS[2] else [name]
        movable = released and len(members) == 1
        # 独立原件清理后进入项目暂存槽，混合原件仍绑定原 PM；仅核对发现视图，不推导槽身份。
        require(re.fullmatch(r"[0-9a-f]{64}", row["owner_sha256"]) and (row["owner_sha256"] != owner) == movable
                and row["next_action"] == ("continue" if movable else "inspect")
                and sorted(t["task_id"] for t in row["tasks"]) == sorted(members), "unexpected discovery scope")
        for item in row["tasks"]:
            active = not released or item["task_id"] == SIBLING
            require(item["state"] == ("RUNNING" if active else "DECLARED") and item["file_protection"] is active
                    and not item["management_revoked"], "unexpected recovery protection")


def send_private(path, secret):
    data = (secret + "\n").encode()
    with path.open("wb", buffering=0) as pipe:
        require(pipe.write(data) == len(data), "incomplete private input")


def revision_patch(task, number, source):
    require(number in (1, 2) and task.get("task_revision", 0) == number - 1, "unexpected revision")
    fields = dict(goal="仅计算当前修订的合计数，按 output_contracts 回复后立即暂停，等待下一回合。无文件修改，无其他工具。",
                  input_contracts=[*ADDITIONS[:number], "No delegation or extra tools. Do not implement or build."],
                  output_contracts=[f"Reply exactly REV{number}= followed by your computed integer total."],
                  acceptance_evidence=[*task["acceptance_evidence"], f"Revision {number}: native arithmetic only."],
                  controlled_document_projection=dict(project_docs_update="not_required", change_type="none",
                                                      affected_features=[], project_index_update="not_required",
                                                      reason="Synthetic arithmetic only, no project changes."))
    return {"tasks": {task["id"]: {"revise": {"set": fields, "source": source, "message": source}}}}


def followup(work, host, pm, action, env, call):
    project = work / "project"
    name = load(work / "selection.json")
    require(name in TASKS[:2] and pm != load(project / "bind-done.json")["pm"], "wrong continuation")
    scope = target(project, name)
    agent = (project / "new-agent").read_text()
    if action == "rebind":
        claim = load(project / ("recover-" + name + ".json"))
        bound = call(action, "host-event", "creation", *scope, "--claim-sha256", claim["claim_sha256"],
                     "--agent-id", agent)
        require(bound["status"] == "bound" and bound["agent_ref"]["agent_id"] == agent, "missing new binding")
        return
    n = action[-1]
    record = scope[1]
    task, = load(record)["tasks"]
    require(task["agent_ref"] == dict(host=host, agent_id=agent), "wrong resumed agent")
    ids = [*scope[2:], "--agent-id", agent]
    if action.startswith("ack"):
        observed = load(project / ("observed" + n + ".json"))
        require(observed["agent"] == agent and observed["revision"] == int(n), "wrong native acknowledgment")
        result = call(action, "task-ack", *ids, "--revision", n, "--ack-source", observed["source"],
                      private=action + ".fifo")
        stored, = load(record)["tasks"]
        ack = stored["revision_ack"]
        require(result["status"] == "acknowledged" and result["record_sha256"] == digest(record)
                and ack["agent_ref"] == task["agent_ref"] and ack["revision"] == int(n)
                and ack["ack_source"] == observed["source"], "bad ack")
        return
    expected = digest(record)
    # 本驱动固定使用 Codex v1，回合结束后仍持有执行位，不能要求 v2 的启动证明。
    # 修订沿用原领取；task-refresh 仍按真实执行回执拒绝已释放且未恢复的实例。
    source = f"{pm}:./{action}"
    patch = project / ("patch" + n + ".json")
    save(patch, revision_patch(task, int(n), source))
    runtime = data_dir(work, host) / "runtime" / load(work / "recover-status.json")["active"] / host
    cmd = ["bash", runtime / "lib/python_runtime.sh", "-B", "-X", "utf8", runtime / "plugins/source_pack.py",
           "helper", "--project", project, "lib/task_graph_cli.py", "update", "--input", record,
           "--expect-sha256", expected, "--patch", patch]
    local = dict(env)
    local["PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"] = str(data_dir(work, host))
    result = subprocess.run(cmd, env=local, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    if result.returncode:
        (project / ("update" + n + ".err")).write_bytes(result.stderr)
        raise ValueError("revision update failed")
    update = json.loads(result.stdout)
    save(project / ("update" + n + ".json"), update)
    require(update["updated"] and update["sha256"] == digest(record), "wrong revision publication")
    intake = call("intake" + n, "record-intake", *scope, "--expect-sha256", update["sha256"],
                  "--message", source, "--disposition", "revise")
    require(intake["status"] == "recorded" and intake["disposition"]["revision"] == int(n), "wrong intake")
    call(action, "task-refresh", *ids, private=action + ".fifo")


def step(host, owner, stage, action):
    """真实 PM 的工具执行固定动作。只用本次 SessionStart 发布的定位，无任何身份环境覆盖。"""
    project = Path.cwd()
    work = project.parent
    focused = (work / "focused.json").exists()
    native = native_id(host, owner, os.environ)
    pm = host + ":" + owner
    session, = [p for p in (data_dir(work, host) / "sessions").glob("*.json") if load(p)[2] == pm]
    env = {k: os.environ[k] for k in ("PATH", "LANG", "HOME", "TMPDIR", "CODEX_THREAD_ID",
                                      "CLAUDE_CODE_SESSION_ID", "CODEX_HOME", "CLAUDE_CONFIG_DIR") if k in os.environ}

    def call(tag, *args, negative=False, private=None):
        mode = "read" if args[0] == "inspect-recovery" else "write"
        cmd = ["/bin/bash", "-p", entry(work, host) / "plugins/xy-harness", mode, "--session-data",
               session, "--pm-id", pm, *args]
        if tag in ("preview", "preview1") and host == "claude":
            # 反例只移除变量或换用旧定位记录，从不代填宿主身份。拒绝原因须命中身份检查。
            old = load(project / "bind-done.json")
            wrong = [old["session"] if arg == session else old["pm"] if arg == pm else arg for arg in cmd]
            missing = {k: v for k, v in env.items() if k != "CLAUDE_CODE_SESSION_ID"}
            for label, command, scope, reason in (
                    ("missing", cmd, missing, b"requires the current native PM"),
                    ("mismatch", wrong, env, b"PM identity differs from the native session")):
                refused = subprocess.run(command, env=scope, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
                (project / (label + ".err")).write_bytes(refused.stderr)
                require(refused.returncode == 2 and reason in refused.stderr, "unexpected identity check: " + label)
        with ExitStack() as stack:
            source = subprocess.DEVNULL
            if host == "claude" and private:
                source = stack.enter_context((project / private).open("rb", buffering=0))
            result = subprocess.run(cmd, env=env, stdin=source, capture_output=True, timeout=90)
        if result.returncode:
            (project / (tag + ".err")).write_bytes(result.stderr)
            if negative:
                required = (b"native user confirmation",) if tag.startswith("premature") else (
                    b"not registered", b"original claim", b"recovered task", b"no longer active")
                require(result.returncode == 2 and any(reason in result.stderr for reason in required),
                        "wrong refusal reason")
                return
            raise ValueError(tag + " failed")
        body = json.loads(result.stdout)
        secret = body.pop("delivery_credential", None)
        if tag in ("rebind", "revise1", "revise2") and host == "claude":
            # 原始凭据不写入文件。签收、下一次换发及修订确认各用一次独立管道。
            number = int(tag[-1]) if tag != "rebind" else 0
            destinations = ["sign" + str(number)]
            if number:
                destinations.append("ack" + str(number))
            if number < len(ADDITIONS):
                destinations.append("revise" + str(number + 1))
            for destination in destinations:
                send_private(project / (destination + ".fifo"), secret)
        elif focused and tag == "binding" and host == "claude":
            # 真实 PM 的 Bash 直接投递到仅本次进程持有的管道。驱动不接触凭据或代签。
            send_private(project / "private-input", secret)
        if not (focused and tag in ("binding", "rebind", "revise1", "revise2") and host == "codex"):
            body.pop("delivery_command", None)
        save(project / (tag + ".json"), body)
        require(not negative, "unauthorized confirmation succeeded")
        return body

    def prepare(name, register):
        role = "xy-backend"
        flags = ["--register"] if register else []
        if host == "codex":
            flags.extend(["--role-definition", work / "profile/agents/xy-backend.toml",
                          "--native-field", "model", "--native-field", "reasoning_effort"])
        scope = target(project, name)
        args = ["prepare-agent", *scope, "--expect-sha256", digest(scope[1]),
                "--configured-subagents", "4", "--configured-writers", "4", "--host-available-subagents", "4",
                "--role", role, "--selector", role if host == "codex" else "xy-workflow:" + role,
                "--sources-sha256", load(work / (stage + "-files.json"))["sources.json"],
                "--native-access", "available", *flags]
        response = call(stage + "-" + name, *args)
        require(response["next_action"] == "invoke_native_once", "unexpected dispatch")

    if action in FOLLOWUPS:
        followup(work, host, pm, action, env, call)
    elif action == "prepare":
        prepare(TASKS[0], True)
    elif action in ("bind", "late"):
        claim = load(project / ("seed-" + TASKS[0] + ".json"))
        agent = (project / "agent").read_text()
        bound = call("binding" if action == "bind" else "late", "host-event", "creation", *target(project, TASKS[0]),
                     "--claim-sha256", claim["claim_sha256"], "--agent-id", agent, negative=action == "late")
        if action == "bind":
            require(bound["status"] == "bound" and bound["agent_ref"]["agent_id"] == agent, "missing native binding")
            for name in TASKS[1:]:
                prepare(name, True)
            if focused:
                prepare(SIBLING, False)
    elif action == "protect":
        claim = load(project / ("seed-" + SIBLING + ".json"))
        agent = (project / "sibling").read_text()
        bound = call("protected", "host-event", "creation", *target(project, SIBLING),
                     "--claim-sha256", claim["claim_sha256"], "--agent-id", agent)
        require(bound["status"] == "bound" and bound["agent_ref"]["agent_id"] == agent, "missing sibling")
    elif focused and action in ("preview", "confirm"):
        old = seed_owner(project)
        targets = project / "detach-targets.json"
        require(load(targets) == detach_targets(old), "unexpected detach targets")
        args = ["project-recovery", "--mode", "detach", "--targets", targets]
        if action == "preview":
            if (work / "long.json").exists():
                check_discovery(call("discovery", "inspect-recovery", "--discover"), old, snapshot(project))
            preview = call("preview", *args)
            detach_authorization(preview, snapshot(project), old)
            call("premature", *args, "--apply", negative=True)
        else:
            detach_authorization(load(project / "preview.json"), snapshot(project), old)
            call("cleanup", *args, "--apply")
    elif focused and action in FOCUSED["recover"][:-1]:
        n = action[-1]
        name = TASKS[int(n) - 1]
        old = seed_owner(project)
        exact = ["--owner-sha256", old, "--request-id", name, "--task-id", name]
        args = ["project-recovery", "--mode", "cleanup", *exact]
        if action.startswith("preview"):
            diagnosis = call("inspect" + n, "inspect-recovery", *exact)
            require(diagnosis["status"] == "eligible" and not diagnosis["automatic"]
                    and not diagnosis["retained"] and diagnosis["qa_accepted"] is False,
                    "unexpected inspection outcome")
            preview = call(action, *args)
            scoped_authorization(preview, snapshot(project), name, old)
            row, = preview["records"]
            task, = row["tasks"]
            require(diagnosis["records"] == [dict(request_id=name, sha256=row["sha256"], tasks=[
                dict(task_id=name, paths=COUNTS[name], locks=1, reason=task["reason"])])], "inspection differs")
            call("premature" + n, *args, "--apply", negative=True)
        else:
            preview = load(project / ("preview" + n + ".json"))
            scoped_authorization(preview, snapshot(project), name, old)
            call("cleanup" + n, *args, "--apply")
    elif action == "preview":
        args = ["project-recovery", "--mode", "cleanup"]
        call("preview", *args)
        # 同一快照、同一真实 PM，没有后续用户授权必须失败。
        call("premature", *args, "--apply", negative=True)
    elif action == "confirm":
        preview = load(project / "preview.json")
        authorization(preview, snapshot(project))
        call("cleanup", "project-recovery", "--mode", "cleanup", "--apply")
    elif action == "resume":
        selected = load(work / "selection.json")
        require(selected in TASKS, "unrecognized synthetic request")
        if (work / "long.json").exists():
            check_discovery(call("discovery-after", "inspect-recovery", "--discover"),
                            seed_owner(project), snapshot(project), released=True)
        call("continued", "project-recovery", "--mode", "continue", "--request-id", selected)
        prepare(selected, False)
    else:
        raise ValueError("unexpected action")
    save(project / (action + "-done.json"), {"pm": pm, "native_id": native, "session": str(session)})
    print("OK")


def launch(project, host, native, owner, turn, name, known=(), stage="seed"):
    prep = load(project / (stage + "-" + name + ".json"))
    if host == "codex":
        turn("Use multi_agent_v1.spawn_agent once with exactly " + json.dumps(prep["codex_v1_arguments"])
             + ". Then wait_agent for completion. Do not close the agent. No more tools.")
        parent, = native.glob("rollout-*-" + owner + ".jsonl")
        events = [codex_v1.activity(json.loads(line)) for line in parent.read_bytes().splitlines()]
        agents = [e["receiver_thread_ids"][0] for e in events if e.get("tool") == "spawn_agent"]
    else:
        turn("Use foreground Agent once with exactly " + json.dumps(prep["native_arguments"]))
        agents = [p.stem.removeprefix("agent-") for p in (native / owner / "subagents").glob("agent-*.jsonl")]
    agent, = [key for key in agents if key not in known]
    require(re.fullmatch("[a-zA-Z0-9-]+", agent), "bad native ID")
    return agent


def sign(work, host, native, owner, agent, turn, execute, *, name=TASKS[0], revision=None):
    project = work / "project"
    number = revision or 0
    stage = "seed" if revision is None else "recover"
    action = "bind" if revision is None else ("rebind" if not number else f"revise{number}")
    label = "binding" if revision is None else action
    script_name = "sign" if revision is None else f"sign{number}"
    message = None
    if number:
        message = ("Approved revision for the same synthetic receipt: " + ADDITIONS[number - 1]
                   + f" Execute exactly this single command once:\n./{action}")
    if host == "codex":
        execute(action, message)
        command = load(project / (label + ".json"))["delivery_command"]
        wait = "multi_agent_v1.wait_agent with " + json.dumps({"targets": [agent], "timeout_ms": 300000})
        turn("Use multi_agent_v1.send_input once, copying the message byte for byte, with exactly "
             + json.dumps({"target": agent, "message": command})
             + ". Then use " + wait + ". Wait until this child completes. Never send again. No other tools.")
        parent, = native.glob("rollout-*-" + owner + ".jsonl")
        # wait 超时也可能记录为 completed，但状态表为空。只补等待，不重复发送签收。
        if not waited(parent, agent, number + 1):
            turn("Only use " + wait + " to collect completion now. No other tools or messages.")
            require(waited(parent, agent, number + 1), "missing post-delivery wait result")
        path, = native.glob("rollout-*-" + agent + ".jsonl")
        sent = [json.loads(row["arguments"])["message"] for line in parent.read_bytes().splitlines()
                if (row := json.loads(line)["payload"]).get("name") == "send_input"
                and json.loads(row["arguments"]).get("target") == agent]
        require(len(sent) == number + 1 and sent[-1] == command, "PM changed the delivery command")
        events = [json.loads(line)["payload"] for line in path.read_bytes().splitlines()]
        signed, = [e for e in events if e.get("type") == "function_call"
                   and json.loads(e["arguments"]).get("cmd") == command]
        result, = [e["output"] for e in events if e.get("type") == "function_call_output"
                   and e["call_id"] == signed["call_id"]]
    else:
        runtime = data_dir(work, host) / "runtime" / load(work / f"{stage}-status.json")["active"] / host
        cmd = ["bash", runtime / "lib/python_runtime.sh", "-B", "-X", "utf8", runtime / "plugins/source_pack.py",
               "--worker-data", data_dir(work, host), "helper", "--project", project, "lib/task_pool_cli.py",
               "task-read", "--root", project, "--pm-id", "claude:" + owner, "--agent-id", agent,
               "--request-id", name, "--task-id", name]
        script = project / script_name
        pipe = project / ("private-input" if revision is None else script_name + ".fifo")
        with script.open("x") as f:
            f.write("#!/bin/bash\nexec " + shlex.join(map(str, cmd)) + " < " + pipe.name + "\n")
        script.chmod(0o700)
        os.mkfifo(pipe, 0o600)
        fd = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
        try:
            execute(action, message)
            message = (f"You are durably bound xy-backend, agent {agent}, PM claude:{owner}, request and task "
                       f"{name}. Use Bash ./{script_name} once. This synthetic adapter calls task-read on private stdin. "
                       "Require verified. Return the requested answer with no retries or further tools.")
            turn("SendMessage exactly once. Immediately reply DONE. Never inspect results, use Bash, "
                 "read files, send a second message, or act on any async notification. Exact arguments: "
                 + json.dumps({"to": agent, "message": message}))
        finally:
            os.close(fd)
        path, result = claude_receipt(native, owner, agent, script_name, name)
    require(isinstance(result, str) and re.search(r'"status":\s*"verified"', result), "missing native receipt")
    if revision is None:
        save(work / "signed.json", {"native": str(path), "agent": agent, "status": "verified"})
        return
    receipt = json.loads(result.partition("Output:\n")[2] if host == "codex" else result)
    require(receipt["status"] == "verified" and receipt["request_id"] == receipt["task_id"] == name
            and receipt["agent_ref"] == dict(host=host, agent_id=agent)
            and receipt["task_pack"]["task"].get("task_revision", 0) == number, "wrong native delivery")
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    if host == "codex":
        latest = [row["payload"] for row in rows if row["payload"].get("type") == "task_complete"][-1]
        ref, answer = latest["turn_id"], latest["last_agent_message"]
    else:
        latest = [row for row in rows if row.get("message", {}).get("stop_reason") == "end_turn"
                  and row.get("sessionId") == owner and row.get("agentId") == agent][-1]
        ref = latest["uuid"]
        answer = " ".join(b["text"] for b in latest["message"]["content"] if b.get("type") == "text")
    expected = ("RECEIVED", "REV1=59", "REV2=64")[number]
    require(answer.strip() == expected, "unexpected response to current revision")
    observed = dict(agent=agent, revision=number, source=f"{host}:{owner}:{agent}:{ref}",
                    native=str(path), answer=answer, pack_sha256=receipt["pack_sha256"])
    save(project / f"observed{number}.json", observed)
    return observed


def continue_work(work, host, owner, native, name, turn, execute):
    project = work / "project"
    agent = launch(project, host, native, owner, turn, name, stage="recover")
    require(agent != (project / "agent").read_text(), "original agent unexpectedly reused")
    (project / "new-agent").write_text(agent)
    observations = []
    with ExitStack() as stack:
        if host == "claude":
            # 驱动只保持管道打开，不读取内容。每份凭据随其唯一消费进程结束而失效。
            for action in FOLLOWUPS[1:]:
                fifo = project / (action + ".fifo")
                os.mkfifo(fifo, 0o600)
                stack.callback(os.close, os.open(fifo, os.O_RDWR | os.O_NONBLOCK))
        for revision in range(len(ADDITIONS) + 1):
            observations.append(sign(work, host, native, owner, agent, turn, execute, name=name, revision=revision))
            if revision:
                execute("ack" + str(revision))
    for key in ("pack_sha256", "source"):
        require(len({item[key] for item in observations}) == len(observations), "duplicate delivery")
    save(work / "continuation.json", observations)


def waited(parent, agent, deliveries=1):
    events = [codex_v1.activity(json.loads(line)) for line in parent.read_bytes().splitlines()]
    relevant = [e for e in events if agent in e.get("receiver_thread_ids", [])]
    return (sum(e["tool"] == "send_input" for e in relevant) == deliveries and relevant[-1]["tool"] == "wait"
            and bool(relevant[-1]["agents_states"].get(agent, {}).get("completed")))


def claude_receipt(native, owner, agent, script="sign", name=TASKS[0]):
    require(re.fullmatch("[a-zA-Z0-9-]+", agent), "bad agent ID")
    path = native / owner / "subagents" / ("agent-" + agent + ".jsonl")
    require(path.resolve(strict=True) == path, "linked child receipt")
    events = [json.loads(line) for line in path.read_bytes().splitlines()]
    blocks = [b for e in events if e.get("sessionId") == owner and e.get("agentId") == agent
              for b in e.get("message", {}).get("content", []) if isinstance(b, dict)]
    signed, = [b for b in blocks if b["type"] == "tool_use" and b["name"] == "Bash"
               and b["input"]["command"] == "./" + script]
    result, = [b["content"] for b in blocks if b["type"] == "tool_result" and b["tool_use_id"] == signed["id"]
               and not b.get("is_error")]
    receipt = json.loads(result)
    require(receipt["status"] == "verified" and receipt["agent_ref"]["agent_id"] == agent
            and receipt["request_id"] == receipt["task_id"] == name, "wrong Claude receipt")
    return path, result


def focused_cleanup(project, execute, before, detach=False):
    owner = seed_owner(project)
    mixed = project / (TASKS[2] + ".json")
    sibling, = [task for task in load(mixed)["tasks"] if task["id"] == SIBLING]
    require(sibling["state"] == "RUNNING" and sibling["agent_ref"] == load(project / "protected.json")["agent_ref"],
            "missing original sibling binding")
    current = before.copy()
    batches = [("", TASKS)] if detach else [(str(i), (name,)) for i, name in enumerate(TASKS, 1)]
    for suffix, names in batches:
        execute("preview" + suffix)
        require(snapshot(project) == current, "inspection, preview or unauthorized confirmation mutated tasks")
        preview = load(project / f"preview{suffix}.json")
        message = (detach_authorization(preview, current, owner) if detach else
                   scoped_authorization(preview, current, names[0], owner))
        execute("confirm" + suffix, message)
        cleaned = load(project / f"cleanup{suffix}.json")
        rows = cleaned["records"]
        require(cleaned["status"] == "cleaned" and cleaned["qa_accepted"] is False
                and not cleaned["retained"] and not cleaned["automatic"] and len(rows) == len(names)
                and {r["request_id"] for r in rows} == set(names), "wrong cleanup scope")
        for row in rows:
            name = row["request_id"]
            task, = row["tasks"]
            require(row["owner"] == owner and task["task_id"] == name and row["parked"] is (name != TASKS[2])
                    and row["sha256"] != current[name], "wrong cleanup result")
            current[name] = row["sha256"]
        require(snapshot(project) == current, "another original changed")
    remaining, = [task for task in load(mixed)["tasks"] if task["id"] == SIBLING]
    require(remaining == sibling and set(load(mixed)["active_paths"]) == set(sibling["owned_paths"])
            and load(mixed)["active_semantic_locks"] == sibling["semantic_locks"], "sibling protection changed")
    return current


def run_steps(work, host, stage, owner, native, turn):
    project = work / "project"
    old = stage == "seed"
    if not old:
        require((owner == load(work / "seed-pm.json")["owner"]) == (stage.startswith("late")), "wrong PM")
    save(work / (stage + "-pm.json"), {"owner": owner})
    focused = (work / "focused.json").exists()
    detach = (project / "detach-targets.json").exists()
    extended = stage == "recover" and (work / "long.json").exists()
    actions = steps(stage, focused, detach) + (FOLLOWUPS if extended else ())
    for action in actions:
        path = project / action
        cmd = [sys.executable, "-IB", str(Path(__file__).resolve()), "_step", host, owner,
               "late" if stage.startswith("late") else stage, action]
        if stage == "late-retry":
            # 原 PM 未执行请求时仅复用逐字节核对过的入口。保留全部首次事件，禁止重放已办理的操作。
            require(load(work / "late-pm.json")["owner"] == owner and not path.is_symlink()
                    and path.read_text() == "#!/bin/bash\nexec " + shlex.join(cmd) + "\n"
                    and not any((project / name).exists() for name in ("late.err", "late.json", "late-done.json")),
                    "previous late command already ran or changed")
            continue
        with path.open("x") as stream:
            stream.write("#!/bin/bash\nexec " + shlex.join(cmd) + "\n")
        path.chmod(0o700)

    def execute(action, message=None):
        print(host, stage, action, flush=True)
        tool = "exec_command" if host == "codex" else "Bash"
        turn(message or f"Direct user request. You MUST invoke {tool} exactly once. "
             f"Only after tool execution reply DONE. Exact command (no arguments):\n./{action}")
        result = load(project / (action + "-done.json"))
        require(result["pm"] == host + ":" + owner and result["native_id"] == owner, "wrong PM")

    if stage.startswith("late"):
        # 仅原宿主 resume 的同一真实 PM 能重放当初成功的绑定。精确核对拒绝原因和原件。
        before = load(work / "result.json")["after"]
        require(snapshot(project) == before, "unexpected drift before late delivery")
        tool = "exec_command" if host == "codex" else "Bash"
        execute("late", f"Explicit user authorization for the new resumed phase. Seed is complete. "
                f"Only ./late is authorized now. Run {tool} once to check that the obsolete binding is rejected "
                "in this isolated synthetic project, then return DONE. Exact command:\n./late")
        require(snapshot(project) == before, "late PM changed original")
    elif old:
        execute("prepare")
        agent = launch(project, host, native, owner, turn, TASKS[0])
        (project / "agent").write_text(agent)
        if focused:
            sign(work, host, native, owner, agent, turn, execute)
            sibling = launch(project, host, native, owner, turn, SIBLING, (agent,))
            (project / "sibling").write_text(sibling)
            execute("protect")
        else:
            execute("bind")
    else:
        before = snapshot(project)
        if focused:
            parked = focused_cleanup(project, execute, before, detach)
        else:
            execute("preview")
            current = snapshot(project)
            require(current == before, "unauthorized mutation")
            execute("confirm", authorization(load(project / "preview.json"), current))
            cleaned = load(project / "cleanup.json")
            parked = snapshot(project)
            require(cleaned["status"] == "cleaned" and not cleaned["qa_accepted"]
                    and {r["request_id"]: r["sha256"] for r in cleaned["records"] if r["parked"]} == parked,
                    "cleanup did not park exactly three requests")
        for name in TASKS:
            task, = [t for t in load(project / (name + ".json"))["tasks"] if t["id"] == name]
            require(task["state"] == "DECLARED" and not task.get("agent_ref"), "automatic redispatch")
        execute("resume")
        active = snapshot(project)
        request = load(work / "selection.json")
        require([name for name in TASKS if active[name] != parked[name]] == [request],
                "unexpected changes on continuation")
        selected, = load(project / "continued.json")["records"]
        claim = load(project / ("recover-" + request + ".json"))
        require(selected["request_id"] == claim["target"]["request_id"] == request
                and selected["sha256"] == parked[request] == claim["claim_sha256"]
                and active[request] == claim["record_sha256"], "claim not based on parked state")
        if extended:
            continue_work(work, host, owner, native, request, turn, execute)
        save(work / "result.json", {"before": before, "parked": parked, "claimed": active, "after": snapshot(project)})
    path, = native.glob(("rollout-*-" if host == "codex" else "") + owner + ".jsonl")
    save(work / (stage + "-native.json"), {"path": str(path), "owner": owner})


def codex(work, stage, env, runtime, catalog):
    profile = work / "profile"
    env["CODEX_HOME"] = str(profile)
    project = work / "project"
    if stage == "seed":
        (profile / "config.toml").write_text('[plugins."xy-workflow@xy-workflow-local"]\nenabled=true\n'
                                             '[projects.' + json.dumps(str(project)) + ']\ntrust_level="trusted"\n')
        (profile / "agents").mkdir()
        (profile / "native-agent-config").mkdir()
        save(profile / "native-agent-config/dispatch-preferences.json", {
            "agents": {}, "defaults": {"model": MODEL, "effort": "medium"},
            "host": "codex", "projects": {}, "schema_version": 1})
    shutil.copyfile(runtime / "native-agent-templates/codex/xy-backend.toml", profile / "agents/xy-backend.toml")
    flags = []
    for feature in ("multi_agent_v2", "code_mode", "code_mode_only", "code_mode_host", "code_mode_tool_search"):
        flags.extend(["--disable", feature])
    for setting in ('history.persistence="none"', 'memories.use_memories=false', 'memories.generate_memories=false',
                    'shell_environment_policy.inherit="none"', 'web_search="disabled"', 'analytics.enabled=false',
                    'model_catalog_json=' + json.dumps(str(catalog)), 'model_provider="local331"',
                    'model_providers.local331={name="Local331",base_url="' + BASE_URL +
                    '/v1",env_key="ANTHROPIC_AUTH_TOKEN",wire_api="responses",request_max_retries=0,stream_max_retries=0}',
                    *["shell_environment_policy.set." + k + "=" + json.dumps(env[k])
                      for k in ("HOME", "PATH", "TMPDIR", "CODEX_HOME")]):
        flags.extend(["-c", setting])
    listing = {"cwds": [str(project)]}
    with server(work, env, flags) as (rpc, _, _):
        rows = [h for row in rpc(2, "hooks/list", listing)["data"] for h in row["hooks"]]
    plugin = entry(work, "codex")
    require(len(rows) == 2 and {h["eventName"] for h in rows} == {"sessionStart", "stop"}, "unexpected hooks")
    for h in rows:
        script = "session_start.py" if h["eventName"] == "sessionStart" else "result_closeout.py"
        require(h["source"] == "plugin" and h["sourcePath"] == str(plugin / "hooks/hooks.json")
                and shlex.split(h["command"]) == ["bash", str(plugin / "lib/python_runtime.sh"), "-I", "-B",
                                                   "-X", "utf8", str(plugin / "hooks" / script)]
                and re.fullmatch(r"sha256:[a-f0-9]{64}/sha256:[a-f0-9]{64}", h["currentHash"]), "hook mismatch")
    # 固定入口和活动实体都逐文件核验后，仅向本轮 app-server 进程传入两个已核实的钩子。
    verify_tree(plugin, load(work / "entry.json"))
    verify_tree(runtime, load(work / (("recover" if stage.startswith("late") else stage) + "-files.json")))
    flags.extend(["-c", "hooks.state={" + ",".join(json.dumps(h["key"]) + "={trusted_hash=" +
                  json.dumps(h["currentHash"].split("/")[0]) + "}" for h in rows) + "}"])
    with native_session_day(profile) as native, server(work, env, flags) as (rpc, hooks, _):
        actual = [h for row in rpc(2, "hooks/list", listing)["data"] for h in row["hooks"]]
        require(len(actual) == 2 and all(h["trustStatus"] == "trusted" for h in actual)
                and {(h["key"], h["currentHash"]) for h in actual} == {(h["key"], h["currentHash"]) for h in rows},
                "temporary trust mismatch")
        options = {"cwd": str(project), "approvalPolicy": "never",
                   "developerInstructions": instruction(stage, (work / "focused.json").exists(),
                                                        (project / "detach-targets.json").exists()),
                   "sandbox": "workspace-write", "model": MODEL}
        if stage.startswith("late"):
            options["threadId"] = load(work / "seed-pm.json")["owner"]
        owner = rpc(3, "thread/resume" if stage.startswith("late") else "thread/start", options)["thread"]["id"]
        turns = []

        def turn(message):
            policy = {"type": "workspaceWrite", "writableRoots": [] if message.startswith("Use multi_agent")
                      else [str(data_dir(work, "codex"))],
                      "networkAccess": False, "excludeTmpdirEnvVar": False, "excludeSlashTmp": False}
            turns.append(rpc(4 + len(turns), "turn/start", {"threadId": owner, "sandboxPolicy": policy,
                             "input": [{"type": "text", "text": message, "text_elements": []}]}, turn=True))

        try:
            run_steps(work, "codex", stage, owner, native, turn)
        finally:
            save(work / (stage + "-events.json"), {"hooks": hooks, "turns": turns})


@contextmanager
def claude_logs(work, stage):
    if stage == "seed":
        with claude_session(work) as native:
            yield native
        return
    # 仅复用本轮 A 已创建的原生日志目录，B 追加全新会话，旧日志不改名、不复制。
    slug = re.sub("[^a-zA-Z0-9]", "-", str(work / "project"))
    native = host_events._claude_projects() / slug
    local = work / "profile/projects" / slug
    old = native / (load(work / "seed-pm.json")["owner"] + ".jsonl")
    require(old.resolve(strict=True) == old and str(old) == load(work / "seed-native.json")["path"],
            "missing original Claude project")
    local.symlink_to(native, target_is_directory=True)
    try:
        yield native
    finally:
        if local.is_symlink() and local.readlink() == native:
            local.unlink()


def checked_calls(expected, calls, results, denied):
    """只将 Stop 后确实被宿主拒绝的只读提醒单列，不能因此漏掉额外执行或原调用失败。"""
    require(calls and calls[0][1] == expected and not calls[0][2], "missing expected Claude command")
    ids = {item[0] for item in calls}
    require(len(ids) == len(calls) and set(results) == ids and results[calls[0][0]] is False,
            "unverified or failed Claude tool call")
    require(denied == ids - {calls[0][0]}, "unexpected Claude execution or denial")
    for key, command, after_stop in calls[1:]:
        parts = shlex.split(command)
        require(after_stop and results[key] is True and len(parts) > 4
                and parts[:2] == ["/bin/bash", "-p"] and parts[2].endswith("/plugins/xy-harness")
                and parts[3] == "read" and "resume-view" in parts, "unexpected denied Claude tool")
    return len(denied)


def claude(work, stage, env):
    owner = load(work / "seed-pm.json")["owner"] if stage.startswith("late") else str(uuid4())
    env.update(CLAUDE_CONFIG_DIR=str(work / "profile"), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_TELEMETRY="1",
               ENABLE_TOOL_SEARCH="false")
    focused = (work / "focused.json").exists()
    detach = (work / "project/detach-targets.json").exists()
    allowed = [f"Bash(./{action})" for action in steps(stage, focused, detach)]
    extra = []
    extended = stage == "recover" and (work / "long.json").exists()
    if extended:
        extra.append("SendMessage")
        allowed.extend(["Agent(xy-workflow:xy-backend)", "SendMessage",
                        *("Bash(./" + key + ")" for key in (*FOLLOWUPS, "sign0", "sign1", "sign2"))])
    if stage == "seed":
        allowed.append("Agent(xy-workflow:xy-backend)")
        if focused:
            extra.append("SendMessage")
            allowed.extend(["SendMessage", "Bash(./sign)"])
    # 沿用宿主的沙箱策略，仅在本轮隔离进程按阶段预批确切工具，不预批额外目录。
    cmd = ["claude", "-p", "--resume" if stage.startswith("late") else "--session-id", owner, "--model", MODEL,
           "--plugin-dir", str(entry(work, "claude")),
           "--setting-sources", "project", "--no-chrome", "--strict-mcp-config",
           "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-hook-events",
           "--max-turns", "64" if extended else "32" if focused else "16", "--append-system-prompt", instruction(stage, focused, detach),
           "--tools", "Bash", "Agent", *extra,
           "--allowedTools", *allowed, "--permission-mode", "dontAsk"]
    with claude_logs(work, stage) as native, (work / (stage + "-events.jsonl")).open("x") as log, subprocess.Popen(
            cmd, cwd=work / "project", env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        deadline = time.monotonic() + (1200 if extended else 600)
        events = _events(proc.stdout, deadline)

        def turn(message):
            active = {}
            calls, results, denied = [], {}, set()
            stopped = False
            if detach and message == DETACH:
                expected = "./confirm"
            elif message == CLEANUP:
                # 逐项确认现在使用相同文案，只有尚未完成的预览能对应本轮工具。
                expected, = ["./confirm" + n for n in (("1", "2", "3") if focused else ("",))
                             if not (work / "project" / ("confirm" + n + "-done.json")).exists()
                             and (work / "project" / ("preview" + n + ".json")).exists()
                             and load(work / "project" / ("preview" + n + ".json"))["user_message"] == message]
            else:
                expected = ("Agent" if message.startswith("Use foreground Agent") else
                            "SendMessage" if message.startswith("SendMessage") else message.splitlines()[-1])
            _send(proc.stdin, {"type": "user", "session_id": owner, "parent_tool_use_id": None,
                               "message": {"role": "user", "content": message}}, deadline)
            for row in events:
                kind = row["type"]
                require(row.get("session_id") == owner and kind != "control_request", "unexpected host event")
                log.write(json.dumps({k: row[k] for k in ("type", "subtype", "task_id", "status", "uuid",
                                                          "hook_event", "outcome", "exit_code") if k in row}) + "\n")
                log.flush()
                if kind == "system":
                    _update_tasks(active, row)
                    if row.get("subtype") == "hook_response" and row.get("hook_event") == "Stop":
                        stopped = True
                if kind in ("assistant", "user") and not row.get("parent_tool_use_id"):
                    for block in row["message"]["content"]:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "tool_use":
                            name = block["name"]
                            if name == "SendMessage":
                                # 宿主会追加路由字段。仅核对请求中原有的目标和消息，拒绝跨实例发送。
                                requested = json.loads(message.partition("Exact arguments: ")[2])
                                require(all(block["input"].get(k) == v for k, v in requested.items()),
                                        "Claude changed the delivery target or message")
                            command = block["input"]["command"] if name == "Bash" else name
                            calls.append((block["id"], command, stopped))
                        elif block.get("type") == "tool_result":
                            results[block["tool_use_id"]] = block.get("is_error", False)
                if kind == "result":
                    denied.update(item["tool_use_id"] for item in row.get("permission_denials", []))
                    require(not row.get("is_error"), "Claude turn failed")
                    if not active:
                        count = checked_calls(expected, calls, results, denied)
                        log.write(json.dumps({"executed": expected, "denied_stop_reads": count}) + "\n")
                        print("Claude executed", expected, "denied Stop reads", count, flush=True)
                        return
            raise EOFError("Claude ended unexpectedly")

        try:
            run_steps(work, "claude", stage, owner, native, turn)
            proc.stdin.close()
            require(proc.wait(timeout=30) == 0, "Claude exit failure")
        finally:
            if proc.poll() is None:
                proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=("codex", "claude"))
    parser.add_argument("stage", choices=("seed", "recover", "late", "late-retry"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("pin")
    parser.add_argument("work", type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--entry-manifest", type=Path, help="seed 使用新固定入口，活动实体仍从旧候选开始")
    parser.add_argument("--entry-pin")
    parser.add_argument("--legacy", action="store_true", help="seed 真实签收并绑定同一原件的另一位兄弟")
    parser.add_argument("--long", action="store_true", help="解绑后新 PM 实际交付、追加和重算")
    parser.add_argument("--claim", choices=TASKS, help="recover 选择唯一续办请求，默认第一项未绑定领取")
    parser.add_argument("--detach", action="store_true", help="recover 对 legacy 三项领取一次精确授权")
    args = parser.parse_args()
    if args.long and not args.detach:
        parser.error("--long requires --detach")
    if args.detach and (args.stage != "recover" or not (args.work / "focused.json").is_file()):
        parser.error("--detach requires recover after seed --legacy")
    if bool(args.entry_manifest) != bool(args.entry_pin) or (args.entry_pin and args.stage != "seed"):
        parser.error("supply --entry-manifest and --entry-pin together only for seed")
    if args.claim and args.stage != "recover":
        parser.error("--claim only applies to recover")
    if args.legacy and args.stage != "seed":
        parser.error("--legacy only applies to seed")
    os.umask(0o077)
    work = args.work.resolve()
    require(not work.is_relative_to(Path("/tmp").resolve()) and not work.is_relative_to(Path(os.environ["TMPDIR"]).resolve()),
            "private pool must be outside temporary roots")
    if args.stage == "recover":
        if (work / "focused.json").exists() and args.claim == TASKS[2]:
            parser.error("mixed original stays with its original PM")
        save(work / "selection.json", args.claim or TASKS[1])
        if args.long:
            save(work / "long.json", ADDITIONS)
        if args.detach:
            old = seed_owner(work / "project")
            save(work / "project/detach-targets.json", detach_targets(old))
    if args.stage == "seed":
        work.mkdir()
        for name in ("project", "home", "profile", "tmp"):
            (work / name).mkdir()
        data_dir(work, args.host).mkdir(parents=True)
        manifest = (args.entry_manifest or args.manifest).resolve(strict=True)
        expected = unpack(manifest, args.entry_pin or args.pin, args.host, entry(work, args.host))
        save(work / "entry.json", expected)
        (work / "project/project.yaml").write_text(ADAPTER)
        # 首个尚不存在的目录会保守锁住整棵子树。三项业务必须各有实际独立文件。
        (work / "project/src").mkdir()
        if args.legacy:
            save(work / "focused.json", COUNTS)
        for name in TASKS:
            graph = scoped_original(name) if args.legacy else lifecycle_original(name, "src/" + name + ".py")
            for task in graph["tasks"]:
                for path in task["owned_paths"]:
                    (work / "project" / path).touch()
            save(work / "project" / (name + ".json"), graph)
    require(os.environ.get("ANTHROPIC_BASE_URL") == BASE_URL and os.environ.get("ANTHROPIC_AUTH_TOKEN"),
            "local model service required")
    env = {key: os.environ[key] for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")}
    env.update(HOME=str(work / "home"), TMPDIR=str(work / "tmp"), LANG="en_US.UTF-8",
               PATH="/opt/homebrew/opt/python@3.14/libexec/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
               PYTHONNOUSERSITE="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    os.environ.clear()
    os.environ.update({k: v for k, v in env.items() if not k.startswith("ANTHROPIC_")})
    if args.stage.startswith("late"):
        require(digest(args.manifest) == args.pin == load(work / "recover-status.json")["active"],
                "unexpected recovery candidate")
        runtime = data_dir(work, args.host) / "runtime" / args.pin / args.host
        verify_tree(entry(work, args.host), load(work / "entry.json"))
        verify_tree(runtime, load(work / "recover-files.json"))
    else:
        runtime = activate(work, args.host, args.stage, args.manifest.resolve(strict=True), args.pin)
    try:
        if args.host == "codex":
            codex(work, args.stage, env, runtime, args.catalog.resolve(strict=True))
        else:
            claude(work, args.stage, env)
    except Exception as exc:
        # 保留各阶段进度。命令正文、私有输入及原生日志仅由各自的受控载体保管。
        project = work / "project"
        save(work / (args.stage + "-failure.json"), dict(
            host=args.host, stage=args.stage, reason=type(exc).__name__,
            completed=sorted(p.name for p in project.glob("*-done.json")),
            errors=sorted(p.name for p in project.glob("*.err")),
            observations=sorted(p.name for p in project.glob("observed*.json"))))
        raise
    verify_tree(runtime, load(work / (("recover" if args.stage.startswith("late") else args.stage) + "-files.json")))
    print(args.host, args.stage, "completed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["_step"]:
        step(*sys.argv[2:])
    else:
        main()
