"""离线核对隔离的原生传输对照。仅统计固定九条消息，不把传输结果当作 Harness 验收。"""

import argparse
import json
from pathlib import Path


TASKS = (
    ("B1", "13+28"), ("W1", "24+31"), ("Q1", "15+46"),
    ("B2", "32+42"), ("W2", "43+39"), ("Q2", "58+34"),
    ("B3", "32+42+3"), ("W3", "43+39+3"), ("Q3", "58+34+3"),
)


def workload():
    """冻结比较双方实际应收到的消息，防止缩减测试工作量。"""
    return [f"No tools. Return only {name}= followed by the integer result of {expr}." for name, expr in TASKS]


def _require(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent native evidence")


def _rows(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def _count(usage, *fields):
    values = [usage.get(field) for field in fields]
    if not all(type(value) is int and value >= 0 for value in values):
        return None
    return sum(values)


def _total(values):
    return sum(values) if values and None not in values else None


def _unique(items, key, value):
    # 同一原生事件的重复投递只计一次，同 ID 不同载荷则不能比较。
    _require(isinstance(key, str) and key and items.setdefault(key, value) == value)


def _answers(results):
    by_agent = {}
    for _, _, agent, text in results:
        by_agent.setdefault(agent, []).append(text)
    return by_agent


def _codex_usage(root, owner, agents, pm_total):
    # Codex 原生 token_count 是线程累计值。缓存输入和推理输出已包含在总量内。
    totals = {}
    for path in (root / "profile/sessions").glob("*/*/*/rollout-*.jsonl"):
        events = _rows(path)
        first = next(events, {})
        _require(first.get("type") == "session_meta")
        meta = first["payload"]
        identity = meta["id"]
        _require(identity not in totals)
        if identity != owner:
            _require(identity in agents and meta["source"]["subagent"]["thread_spawn"]["parent_thread_id"] == owner)
        # 每次新回合必须重新出现用量和匹配终态。尾轮截断时不能沿用上轮累计值。
        active = last = None
        completed = {}
        for event in events:
            payload = event["payload"]
            kind = payload.get("type")
            if kind == "task_started":
                _require(active is None)
                active, last = payload["turn_id"], None
            elif kind == "token_count" and active:
                info = payload.get("info") or {}
                last = _count(info.get("total_token_usage") or {}, "total_tokens")
            elif kind == "task_complete":
                _require(active and active == payload["turn_id"] and active not in completed)
                completed[active] = (payload.get("last_agent_message"), last)
                active = None
        if active or not completed or any(total is None for _, total in completed.values()):
            last = None
        elif identity == owner:
            if last != pm_total:
                last = None
        elif [text for text, _ in completed.values()] != agents[identity]:
            last = None
        totals[identity] = last
    return totals.get(owner), _total([totals.get(agent) for agent in agents])


def _codex(root, rows):
    calls, pending, results = {}, {}, []
    owner = pm_total = None
    for row in rows:
        if row["type"] == "turn.completed":
            pm_total = _count(row.get("usage") or {}, "input_tokens", "output_tokens")
        if row["type"] == "thread.started":
            _require(owner is None)
            owner = row["thread_id"]
        if row["type"] != "item.completed" or row["item"]["type"] != "collab_tool_call":
            continue
        item = row["item"]
        _require(owner and item["sender_thread_id"] == owner)
        if item["id"] in calls:
            _require(calls[item["id"]] == item)
            continue
        _unique(calls, item["id"], item)
        if item["tool"] in ("spawn_agent", "send_input"):
            agent, = item["receiver_thread_ids"]
            _require(item["status"] == "completed" and agent not in pending)
            pending[agent] = (item["tool"] == "spawn_agent", item["prompt"])
        elif item["tool"] == "wait":
            # send_input 返回的状态可能仍是上次回复，必须等本轮完成。
            for agent, state in item["agents_states"].items():
                if state["status"] == "completed":
                    results.append((*pending.pop(agent), agent, state["message"]))
    _require(not pending)
    pm, workers = _codex_usage(root, owner, _answers(results), pm_total)
    return results, pm, workers, 0, None


def claude_message_tokens(path, owner, agent=None, expected=None):
    """按单个原生会话核对消息累计值，返回含缓存的输入与输出总量。"""
    messages, replies = {}, {}
    if not path.is_file():
        return None
    for row in _rows(path):
        if row.get("type") != "assistant" or row["message"].get("model") == "<synthetic>":
            continue
        _require(row["sessionId"] == owner and row.get("agentId") == agent
                 and row.get("isSidechain") == (agent is not None))
        message = row["message"]
        # 同一次模型响应可分成多个内容块。只取同一线程、同一消息的最后一次用量，
        # 不将复用前的历史再次计入，也不把子代理通知中的上下文长度当累计用量。
        identity = message.get("id")
        _require(isinstance(identity, str) and identity)
        messages[identity] = _count(message.get("usage") or {}, "input_tokens", "output_tokens",
                                    "cache_read_input_tokens", "cache_creation_input_tokens")
        if agent and message.get("stop_reason") == "end_turn":
            for block in message.get("content", []):
                if block.get("type") == "text":
                    _unique(replies, identity, block["text"])
    # 同一 ID 的 thinking 与 text 合计一次，但不能把只有首轮的日志当成三轮。
    if agent and list(replies.values()) != expected:
        return None
    return _total(list(messages.values()))


def _claude(root, rows):
    calls, events, turns, errors = {}, {}, {}, set()
    owner = None
    for row in rows:
        if row.get("parent_tool_use_id"):
            continue
        owner = owner or row["session_id"]
        _require(owner and owner == row["session_id"])
        if row["type"] == "result":
            _require(not row.get("is_error"))
            _unique(turns, row["uuid"], row.get("usage") or {})
        if row.get("subtype") == "task_notification":
            _require(row["status"] == "completed")
            _unique(events, row["tool_use_id"], row)
        for block in row.get("message", {}).get("content", []):
            if block.get("type") == "tool_use" and block["name"] in ("Agent", "SendMessage"):
                _unique(calls, block["id"], block)
            if block.get("type") == "tool_result" and block.get("is_error"):
                errors.add(block["tool_use_id"])
    _require(calls.keys() == events.keys())
    results = []
    for key, call in calls.items():
        event = events[key]
        create = call["name"] == "Agent"
        if not create:
            _require(call["input"]["to"] == event["task_id"])
        results.append((create, call["input"]["prompt" if create else "message"], event["task_id"], event["summary"]))
    # 以原生主日志核对每次 result 的增量。通知单列，不加入总用量。
    pm = _total([_count(u, "input_tokens", "output_tokens", "cache_read_input_tokens",
                        "cache_creation_input_tokens") for u in turns.values()])
    notifications = _total([_count(event.get("usage") or {}, "total_tokens") for event in events.values()])
    parents = list((root / "profile/projects").glob("*/*.jsonl"))
    _require(len(parents) <= 1)
    if not parents:
        return results, None, None, len(errors), notifications
    parent = parents[0]
    _require(parent.stem == owner)
    observed = claude_message_tokens(parent, owner)
    _require(pm is None or observed is None or observed == pm)
    directory = parent.parent / owner / "subagents"
    agents = _answers(results)
    _require(all(isinstance(agent, str) and agent.isalnum() for agent in agents))
    workers = _total([claude_message_tokens(directory / f"agent-{agent}.jsonl", owner, agent, agents[agent])
                      for agent in agents])
    return results, observed if pm is not None else None, workers, len(errors), notifications


def measure(root, host, *, reuse):
    """核对一次固定对照的原生调用及结果。缺失用量为 None，不能解读为节省。"""
    _require(host in ("claude", "codex") and json.loads((root / "exit.json").read_bytes())["exit"] == 0)
    rows = _rows(root / "real.log")
    results, pm, workers, errors, notifications = (_codex if host == "codex" else _claude)(root, rows)
    _require([entry[1] for entry in results] == workload())
    created = set()
    lanes = {}
    for (name, expr), (create, _, agent, answer) in zip(TASKS, results, strict=True):
        _require(isinstance(agent, str) and agent and create == (not reuse or name[1] == "1"))
        _require(answer.strip().replace("= ", "=") == f"{name}={sum(map(int, expr.split('+')))}")
        if create:
            _require(agent not in created)
            created.add(agent)
            lanes[name[0]] = agent
        else:
            _require(lanes[name[0]] == agent)
    return dict(host=host, tasks=len(results), instances=len(created), followups=len(results) - len(created),
                pm_tokens=pm, worker_tokens=workers, total_tokens=_total([pm, workers]),
                notification_tokens=notifications, tool_errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=("codex", "claude"))
    parser.add_argument("fresh", type=Path)
    parser.add_argument("reuse", type=Path)
    args = parser.parse_args()
    print(json.dumps({"fresh": measure(args.fresh, args.host, reuse=False),
                      "reuse": measure(args.reuse, args.host, reuse=True)}, indent=2))
