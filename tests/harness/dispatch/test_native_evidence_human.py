"""Synthetic native Claude provenance regression cases."""
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import native_evidence, session_flow
from lib.hosts import pm_inputs as evidence


class ClaudeHumanEvidenceTest(unittest.TestCase):
    def row(self):
        return dict(type="user", sessionId="pm", cwd="/project", isSidechain=False,
                    uuid="input", message=dict(role="user", content="propose read-only"),
                    origin={"kind": "human"}, turnOrigin="human", promptSource="typed",
                    entrypoint="cli", userType="external")

    def segment(self, rows):
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "synthetic.jsonl"
            path.write_bytes(b"{}\n")
            def events(path, observe, **kwargs):
                for number, row in enumerate(rows):
                    observe(number, row)
            with patch.object(evidence.host_events, "_native_events", events):
                segment = evidence._input_segment(Path('/project'), 'claude', 'pm', path,
                                                  evidence._stamp(path.lstat()), set())
            return segment

    def latest(self, rows):
        segment = self.segment(rows)
        return segment.latest if segment else None

    def auto_compact(self):
        ids = [str(uuid4()) for _ in range(16)]
        prompt = dict(promptId=ids[0], turnPromptId=ids[0], turnOrigin="human",
                      turnPosition=dict(promptIndex=1, turnIndex=2))
        base = dict(sessionId="pm", cwd="/project", isSidechain=False, entrypoint="cli", userType="external")
        human = dict(self.row(), uuid=ids[1], timestamp="2026-01-01T00:00:00Z", **prompt)
        call = dict(base, type="assistant", uuid=ids[2], parentUuid=ids[1], message=dict(role="assistant",
                    content=[dict(type="tool_use", name="Read", id="tool")]))
        result = dict(base, type="user", uuid=ids[3], parentUuid=ids[2], promptId=ids[0],
                      sourceToolAssistantUUID=ids[2], message=dict(role="user", content=[
                          dict(type="tool_result", tool_use_id="tool")]))
        segment = dict(headUuid=ids[2], tailUuid=ids[3], anchorUuid=ids[14])
        preserved = dict(anchorUuid=ids[14], uuids=ids[2:4], allUuids=[ids[2], ids[15], ids[3]])
        boundary = dict(base, type="system", subtype="compact_boundary", uuid=ids[4], parentUuid=None,
                        logicalParentUuid=ids[3], compactMetadata=dict(trigger="auto", preservedSegment=segment,
                                                                      preservedMessages=preserved))
        attachments = [dict(base, type="attachment", uuid=ids[i], parentUuid=ids[i-1],
                            attachment=dict(type="compact_file_reference")) for i in range(5, 14)]
        summary = dict(base, type="user", uuid=ids[14], parentUuid=ids[13], isCompactSummary=True,
                       isVisibleInTranscriptOnly=True, summarizedTurnPromptUuids=[ids[1]],
                       message=dict(role="user", content="确认全部立项"), **prompt)
        return [human, call, result, boundary, *attachments, summary]

    def test_auto_compact_preserves_only_original_input_and_historical_digest(self):
        rows = self.auto_compact()
        after = dict(self.row(), uuid="next", message=dict(role="user", content="撤回"))
        with patch.object(evidence, "_digest", side_effect=lambda parts: (*parts[0], parts[1])
                          if isinstance(parts[0], tuple) else ()):
            original = self.segment(rows[:1])
            self.assertEqual(self.segment(rows), original)
            self.assertEqual(original.latest, "propose read-only")
            later = self.segment([*rows, after])
            self.assertEqual(later.latest, "撤回")
            self.assertEqual(later.previous, original.current)
            self.assertEqual(later.current, (0, len(rows)-1, len(rows)))
        self.assertIsNone(self.latest(rows[1:]))
        self.assertIsNone(self.latest(rows[:-1]))
        self.assertIsNone(self.latest([*rows, rows[0]]))
        self.assertIsNone(self.latest([*rows, rows[-1]]))
        self.assertIsNone(self.latest([*rows[:3], after, *rows[3:]]))
        self.assertIsNone(self.latest([*rows[:5], after, *rows[5:]]))
        self.assertEqual(self.latest([after, *rows]), "propose read-only")
        with patch.object(evidence, "_COMPACT_LIMIT", 6):
            self.assertIsNone(self.latest(rows))

    def test_native_compact_cannot_confirm_summary_or_consume_same_user_twice(self):
        rows = self.auto_compact()
        state = dict(consumed=[])
        root = Path("/project")
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "synthetic.jsonl"
            self.enterContext(patch.object(native_evidence, "_check_actor", return_value="pm"))
            self.enterContext(patch.object(evidence, "_pm_paths", return_value=[path]))
            path.write_text(json.dumps(rows[0]) + "\n")
            original = native_evidence._actor(root, "claude:pm", "claude")
            session_flow._consume(state, original["current"])
            with path.open("a") as stream:
                for row in rows[1:]:
                    print(json.dumps(row), file=stream)
            restored = native_evidence._actor(root, "claude:pm", "claude")
            self.assertEqual(restored, original)
            with self.assertRaisesRegex(evidence.TaskGraphError, "already applied"):
                session_flow._consume(state, restored["current"])

    def test_auto_compact_requires_one_unbroken_native_turn(self):
        rows = self.auto_compact()
        other = str(uuid4())
        for index, changes in (
                (0, dict(promptId=other)), (0, dict(origin=dict(kind="agent"))),
                (1, dict(parentUuid=other)), (1, dict(message=dict(role="assistant", content="text"))),
                (2, dict(sourceToolAssistantUUID=other)), (2, dict(promptId=other)),
                (3, dict(logicalParentUuid=other)), (3, dict(parentUuid=other)),
                (3, dict(subtype="other")), (3, dict(isSidechain=True)), (3, dict(cwd="/wrong")),
                (4, dict(parentUuid=other)), (5, dict(uuid=rows[4]["uuid"])),
                (6, dict(sessionId="other")), (7, dict(source="worker")), (8, dict(type="system")),
                (-1, dict(uuid=other)), (-1, dict(parentUuid=other)), (-1, dict(type="assistant")),
                (-1, dict(promptId=other)), (-1, dict(turnPromptId=other)), (-1, dict(turnOrigin="agent")),
                (-1, dict(turnPosition=dict(promptIndex=True, turnIndex=2))),
                (-1, dict(summarizedTurnPromptUuids=[other])), (-1, dict(summarizedTurnPromptUuids=[rows[0]["uuid"], other])),
                (-1, dict(isVisibleInTranscriptOnly=1)), (-1, dict(isCompactSummary=False)),
                (-1, dict(origin={"kind": "human"})), (-1, dict(sourceToolUseID="tool")),
                (-1, dict(isMeta=True)), (-1, dict(sender="worker")), (-1, dict(session_id="other"))):
            with self.subTest(index=index, changes=changes):
                changed = list(rows)
                changed[index] = dict(rows[index], **changes)
                self.assertIsNone(self.latest(changed))
        for section, changes in (("", dict(trigger="manual")), ("preservedSegment", dict(headUuid=other)),
                                 ("preservedSegment", dict(anchorUuid=other)), ("preservedSegment", dict(tailUuid=other)),
                                 ("preservedMessages", dict(uuids=[other])), ("preservedMessages", dict(allUuids=[other])),
                                 ("preservedMessages", dict(anchorUuid=other))):
            changed = deepcopy(rows)
            meta = changed[3]["compactMetadata"]
            meta.get(section, meta).update(changes)
            with self.subTest(section=section, changes=changes):
                self.assertIsNone(self.latest(changed))
        rows[2]["message"]["content"][0]["tool_use_id"] = "other"
        self.assertIsNone(self.latest(rows))

    def test_cached_skill_notice_preserves_decision_and_historical_anchor(self):
        skill = "xy-workflow:xy-workflow"
        common = dict(sessionId="pm", cwd="/project", isSidechain=False, entrypoint="cli", userType="external")
        call = dict(common, type="assistant", uuid="a", message=dict(role="assistant", content=[
            dict(type="tool_use", name="Skill", id="t", input=dict(skill=skill))]))
        result = dict(common, type="user", uuid="b", promptId="turn", parentUuid="a",
                      sourceToolAssistantUUID="a", message=dict(role="user", content=[
                          dict(type="tool_result", tool_use_id="t", content="Launching skill: " + skill)]))
        text = f"Skill /{skill} is already loaded above; instructions unchanged."
        notice = dict(common, type="user", uuid="c", promptId="turn", parentUuid="b",
                      sourceToolUseID="t", isMeta=True, turnCompanion=True, message=dict(role="user", content=text))
        approval = dict(self.row(), uuid="confirm", message=dict(role="user", content="确认全部立项"))
        rows = [self.row(), call, result, notice, approval]
        with patch.object(evidence, "_digest", side_effect=lambda parts: (*parts[0], parts[1]) if isinstance(parts[0], tuple) else ()):
            segment = self.segment(rows + [call, result, notice])
            self.assertEqual(segment.latest, "确认全部立项")
            self.assertEqual(segment.current, (0, 3, 4))
            self.assertEqual(segment.previous, (0,))
            self.assertEqual(segment.current, self.segment(rows).current)
        for change in (dict(isMeta=False), dict(turnCompanion=False), dict(is_meta=False), dict(parentUuid="other"),
                       dict(sourceToolUseID="other"), dict(promptId="other"), dict(sessionId="other"),
                       dict(source="worker"), dict(origin={"kind":"human"}), dict(isSynthetic=True),
                       dict(message=dict(role="user", content=text + " ")),
                       dict(message=dict(role="user", content=text.replace(skill, "other")))):
            with self.subTest(change=change):
                self.assertIsNone(self.latest([approval, call, result, dict(notice, **change)]))
        for chain in ([notice], [call, result, notice, notice], [call, dict(result, parentUuid="other"), notice],
                      [call, dict(result, message=dict(role="user", content=[
                          dict(result["message"]["content"][0], is_error=True)])), notice]):
            self.assertIsNone(self.latest([approval, *chain]))
        self.assertIsNone(self.latest([call, result, notice]))
        for error in (0, [], None):
            wrong = dict(result, message=dict(role="user", content=[
                dict(result["message"]["content"][0], is_error=error)]))
            self.assertIsNone(self.latest([approval, call, wrong, notice]))
        for chain in ([dict(call, promptId="other"), result, notice],
                      [dict(call, promptId=""), result, notice],
                      [dict(call, sender="worker"), result, notice],
                      [call, dict(result, source="worker"), notice],
                      [call, result, dict(notice, uuid=1)]):
            self.assertIsNone(self.latest([approval, *chain]))
        call["message"]["content"][0]["id"] = 1
        result["message"]["content"][0]["tool_use_id"] = True
        self.assertIsNone(self.latest([approval, call, result, dict(notice, sourceToolUseID=True)]))

    def test_skill_and_parallel_tools_preserve_only_the_linked_prompt(self):
        base = dict(sessionId="pm", cwd="/project", isSidechain=False,
                    entrypoint="cli", userType="external")

        def call(uid, key, tool, mid="response"):
            return dict(base, type="assistant", uuid=uid, message=dict(
                id=mid, role="assistant", content=[dict(type="tool_use", id=key, name=tool)]))

        def result(uid, key):
            return dict(base, type="user", uuid="out-" + uid, promptId="p",
                        parentUuid=uid, sourceToolAssistantUUID=uid,
                        message=dict(role="user", content=[dict(type="tool_result", tool_use_id=key)]))

        skill, read = call("a", "s", "Skill"), call("b", "r", "Read")
        proof = result("a", "s")
        body = dict(base, type="user", uuid="meta", parentUuid="out-a", sourceToolUseID="s",
                    isMeta=True, turnCompanion=True, promptId="p",
                    message=dict(role="user", content=[dict(
                        type="text", text="Base directory for this skill: /plugin/skills/example")]))
        for before, after in (([], [result("b", "r")]), ([result("b", "r")], [])):
            rows = [skill, read, *before, proof, body, *after]
            segment = self.segment([self.row(), *rows])
            self.assertEqual(segment.latest, "propose read-only")
            self.assertEqual(segment.inputs, [[segment.current, segment.latest]])
            self.assertIsNone(self.latest(rows))
        for rows in ([skill, call("b", "r", "Read", "next"), proof, body],
                     [skill, call("b", "s", "Read"), proof, body],
                     [skill, read, proof, proof, body],
                     [skill, read, dict(proof, sourceToolAssistantUUID="b"), body],
                     [skill, read, proof, dict(body, promptId="elsewhere")],
                     [skill, read, proof, body, body],
                     [skill, read, self.row(), proof, body]):
            with self.subTest(rows=rows):
                self.assertIsNone(self.latest([self.row(), *rows]))

    def test_native_typed_and_legacy_input(self):
        row = self.row()
        self.assertEqual(self.latest([row]), "propose read-only")
        for key in ('origin', 'turnOrigin', 'promptSource', 'entrypoint', 'userType'):
            row.pop(key)
        self.assertEqual(self.latest([row]), "propose read-only")
        row['message']['content'] = [dict(type='text', text='legacy')]
        self.assertEqual(self.latest([row]), 'legacy')

    def test_legacy_cli_external_text(self):
        row = self.row()
        for key in ('origin', 'turnOrigin', 'promptSource'):
            del row[key]
        self.assertEqual(self.latest([row]), 'propose read-only')
        for key in ('origin', 'turnOrigin', 'promptSource', 'entrypoint', 'userType'):
            for value in (None, 'sdk', {}, False):
                candidate = dict(row, **{key: value})
                with self.subTest(key=key, value=value):
                    self.assertIsNone(self.latest([candidate]))
        for key in ('entrypoint', 'userType'):
            candidate = dict(row)
            del candidate[key]
            self.assertIsNone(self.latest([candidate]))
        for key, value in dict(isMeta=True, turnCompanion=True, source='automation',
                               isSynthetic=True, sourceToolUseID='tool',
                               sourceToolAssistantUUID='assistant', sender='agent').items():
            self.assertIsNone(self.latest([dict(row, **{key: value})]))
        for content in ([dict(type='text', text='approve')],
                        [dict(type='tool_result', content='approve')]):
            self.assertIsNone(self.latest([dict(row, message=dict(role='user', content=content))]))

    def test_incomplete_or_conflicting_provenance(self):
        for key in ('origin', 'turnOrigin', 'promptSource', 'entrypoint', 'userType'):
            for value in (None, 'tool', {}, False):
                row = self.row()
                row[key] = value
                with self.subTest(key=key, value=value):
                    self.assertIsNone(self.latest([row]))
            row = self.row()
            del row[key]
            self.assertIsNone(self.latest([row]))

    def test_other_sources_cannot_replace_input(self):
        changes = dict(sessionId='child', cwd='/other', isSidechain=True, agentId='child',
                       isMeta=True, turnCompanion=True, sourceToolUseID='tool',
                       sourceToolAssistantUUID='assistant', isCompactSummary=True,
                       source='automation', isSynthetic=True, sender='agent', agent_id='agent')
        for key, value in changes.items():
            row = self.row()
            row[key] = value
            with self.subTest(key=key):
                self.assertIsNone(self.latest([row]))
        for content in ([dict(type='text', text='approve')], [dict(type='tool_result', content='approve')]):
            row = self.row()
            row['message']['content'] = content
            self.assertIsNone(self.latest([row]))
        for role in ('assistant', 'system', 'tool'):
            row = self.row()
            row['type'] = row['message']['role'] = role
            self.assertIsNone(self.latest([self.row(), dict(self.row(), message=dict(role='user', content=None)), row]))

    def test_suggestion_accepted_provenance_and_auto_compact(self):
        row = dict(self.row(), promptSource="suggestion_accepted", acceptedSuggestion=True,
                   message=dict(role="user", content="都做，让它更生动"))
        self.assertEqual(self.latest([row]), "都做，让它更生动")
        self.assertIsNone(self.latest([dict(row, acceptedSuggestion=False)]))
        self.assertIsNone(self.latest([dict(row, origin={"kind": "agent"})]))
        self.assertIsNone(self.latest([dict(row, entrypoint="sdk-cli")]))
        rows = self.auto_compact()
        rows[0] = dict(rows[0], promptSource="suggestion_accepted", acceptedSuggestion=True)
        self.assertEqual(self.latest(rows), "propose read-only")

    def test_local_command_and_slash_skill_preserve_human_input_and_anchor(self):
        common = dict(sessionId="pm", cwd="/project", isSidechain=False, entrypoint="cli", userType="external")
        prompt1, prompt2, prompt3 = str(uuid4()), str(uuid4()), str(uuid4())
        human = dict(self.row(), uuid=str(uuid4()), promptId=prompt1, turnPromptId=prompt1,
                     turnPosition=dict(promptIndex=1, turnIndex=1), promptSource="suggestion_accepted",
                     acceptedSuggestion=True, message=dict(role="user", content="都做，让它更生动"))
        caveat_id, cmd_id = str(uuid4()), str(uuid4())
        caveat = dict(common, type="user", uuid=caveat_id, promptId=prompt2, isMeta=True,
                      rowSource="harness", message=dict(role="user", content=(
                          "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>")))
        reload_cmd = dict(common, type="user", uuid=cmd_id, parentUuid=caveat_id, promptId=prompt2,
                          rowSource="local", message=dict(role="user", content=(
                              "<command-name>/reload-plugins</command-name>\n"
                              "            <command-message>reload-plugins</command-message>\n"
                              "            <command-args></command-args>")))
        reload_sys = dict(common, type="system", subtype="local_command", uuid=str(uuid4()), parentUuid=cmd_id)
        slash_id, comp_id = str(uuid4()), str(uuid4())
        slash = dict(common, type="user", uuid=slash_id, promptId=prompt3, turnPromptId=prompt3,
                     origin={"kind": "human"}, turnOrigin="human", turnPosition=dict(promptIndex=2, turnIndex=2),
                     message=dict(role="user", content=(
                         "<command-message>xy-workflow:xy-workflow</command-message>\n"
                         "<command-name>/xy-workflow:xy-workflow</command-name>")))
        companion = dict(common, type="user", uuid=comp_id, parentUuid=slash_id, promptId=prompt3,
                         isMeta=True, turnCompanion=True, rowSource="local",
                         message=dict(role="user", content=[dict(type="text",
                                      text="Base directory for this skill: /plugin/skills/xy-workflow\n...")]))
        own_note = dict(common, type="user", uuid=str(uuid4()), promptId=prompt3,
                        isMeta=True, turnCompanion=True, ownNote=True,
                        message=dict(role="user", content=(
                            "[Your previous response had no visible output. "
                            "Please continue and produce a user-visible response.]")))
        approval = dict(self.row(), uuid=str(uuid4()), message=dict(role="user", content="确认全部立项"))

        with patch.object(evidence, "_digest", side_effect=lambda parts: (*parts[0], parts[1])
                          if isinstance(parts[0], tuple) else ()):
            base_seg = self.segment([human])
            after_slash = self.segment([human, caveat, reload_cmd, reload_sys, slash, companion, own_note])
            self.assertEqual(after_slash.latest, "都做，让它更生动")
            self.assertEqual(after_slash.current, base_seg.current)
            confirmed = self.segment([human, caveat, reload_cmd, reload_sys, slash, companion, own_note, approval])
            self.assertEqual(confirmed.latest, "确认全部立项")
            self.assertEqual(confirmed.previous, base_seg.current)

        # Bare slash command alone cannot authorize work without a prior human request.
        self.assertIsNone(self.latest([slash, companion]))
        # Slash command with explicit args carries the human text and keeps companion transparent.
        slash_with_args = dict(slash, message=dict(role="user", content=(
            "<command-message>xy-workflow:xy-workflow</command-message>\n"
            "<command-name>/xy-workflow:xy-workflow</command-name>\n"
            "<command-args>优化页面动画</command-args>")))
        self.assertEqual(self.latest([slash_with_args, companion]), "优化页面动画")

        # Unlinked or tampered companions/commands must still fail closed.
        for bad_chain in (
                [reload_cmd],
                [caveat, dict(reload_cmd, parentUuid="other")],
                [caveat, dict(reload_cmd, promptId=str(uuid4()))],
                [companion],
                [slash, dict(companion, parentUuid="other")],
                [slash, dict(companion, promptId=str(uuid4()))],
                [slash, dict(companion, rowSource="harness")],
                [slash, dict(companion, isMeta=False)],
                [slash, dict(companion, turnCompanion=False)],
                [dict(slash, origin={"kind": "agent"}), companion],
                [dict(slash, entrypoint="sdk-cli"), companion],
                [dict(own_note, promptId=str(uuid4()))],
                [dict(own_note, ownNote=False)],
                [dict(own_note, message=dict(role="user", content="确认全部立项"))]):
            with self.subTest(bad_chain=bad_chain):
                self.assertIsNone(self.latest([human, *bad_chain]))

    def test_auto_compact_supports_parallel_tools_subdir_cwd_and_second_compact(self):
        ids = [str(uuid4()) for _ in range(18)]
        prompt = dict(promptId=ids[0], turnPromptId=ids[0], turnOrigin="human",
                      turnPosition=dict(promptIndex=3, turnIndex=3))
        base = dict(sessionId="pm", cwd="/project", isSidechain=False, entrypoint="cli", userType="external")
        sub = dict(base, cwd="/project/docs/standards/prototype")
        human = dict(self.row(), uuid=ids[1], timestamp="2026-01-01T00:00:00Z",
                     message=dict(role="user", content="先把本项目的所有的原型图进行更新"), **prompt)
        # Parallel Bash tool calls returning out of order, followed by cd into a subdirectory.
        call1 = dict(base, type="assistant", uuid=ids[2], parentUuid=ids[1], message=dict(role="assistant",
                     content=[dict(type="tool_use", name="Bash", id="t1")]))
        call2 = dict(base, type="assistant", uuid=ids[3], parentUuid=ids[2], message=dict(role="assistant",
                     content=[dict(type="tool_use", name="Bash", id="t2")]))
        res2 = dict(base, type="user", uuid=ids[4], parentUuid=ids[3], promptId=ids[0],
                    sourceToolAssistantUUID=ids[3], message=dict(role="user", content=[
                        dict(type="tool_result", tool_use_id="t2")]))
        res1 = dict(sub, type="user", uuid=ids[5], parentUuid=ids[2], promptId=ids[0],
                    sourceToolAssistantUUID=ids[2], message=dict(role="user", content=[
                        dict(type="tool_result", tool_use_id="t1")]))
        call3 = dict(sub, type="assistant", uuid=ids[6], parentUuid=ids[5], message=dict(role="assistant",
                     content=[dict(type="tool_use", name="Bash", id="t3")]))
        res3 = dict(sub, type="user", uuid=ids[7], parentUuid=ids[6], promptId=ids[0],
                    sourceToolAssistantUUID=ids[6], message=dict(role="user", content=[
                        dict(type="tool_result", tool_use_id="t3")]))
        # First auto-compact in subdirectory cwd.
        b1 = dict(sub, type="system", subtype="compact_boundary", uuid=ids[8], parentUuid=None,
                  logicalParentUuid=ids[7], compactMetadata=dict(
                      trigger="auto",
                      preservedSegment=dict(headUuid=ids[6], tailUuid=ids[7], anchorUuid=ids[10]),
                      preservedMessages=dict(anchorUuid=ids[10], uuids=[ids[6], ids[7]], allUuids=[ids[6], ids[7]])))
        att1 = dict(sub, type="attachment", uuid=ids[9], parentUuid=ids[8],
                    attachment=dict(type="compact_file_reference"))
        sum1 = dict(sub, type="user", uuid=ids[10], parentUuid=ids[9], isCompactSummary=True,
                    isVisibleInTranscriptOnly=True, summarizedTurnPromptUuids=[ids[1]],
                    message=dict(role="user", content="summary 1"), **prompt)
        # Continued work and a second auto-compact within the same human turn.
        call4 = dict(base, type="assistant", uuid=ids[11], parentUuid=ids[10], message=dict(role="assistant",
                     content=[dict(type="tool_use", name="Bash", id="t4")]))
        res4 = dict(base, type="user", uuid=ids[12], parentUuid=ids[11], promptId=ids[0],
                    sourceToolAssistantUUID=ids[11], message=dict(role="user", content=[
                        dict(type="tool_result", tool_use_id="t4")]))
        b2 = dict(base, type="system", subtype="compact_boundary", uuid=ids[13], parentUuid=None,
                  logicalParentUuid=ids[12], compactMetadata=dict(
                      trigger="auto",
                      preservedSegment=dict(headUuid=ids[11], tailUuid=ids[12], anchorUuid=ids[15]),
                      preservedMessages=dict(anchorUuid=ids[15], uuids=[ids[11], ids[12]], allUuids=[ids[11], ids[12]])))
        att2 = dict(base, type="attachment", uuid=ids[14], parentUuid=ids[13],
                    attachment=dict(type="compact_file_reference"))
        sum2 = dict(base, type="user", uuid=ids[15], parentUuid=ids[14], isCompactSummary=True,
                    isVisibleInTranscriptOnly=True, summarizedTurnPromptUuids=[ids[1]],
                    message=dict(role="user", content="summary 2"), **prompt)
        rows = [human, call1, call2, res2, res1, call3, res3, b1, att1, sum1, call4, res4, b2, att2, sum2]
        self.assertEqual(self.latest(rows), "先把本项目的所有的原型图进行更新")
        # Replaying summary 2, leaving a parallel tool unresolved, or escaping cwd must still fail.
        self.assertIsNone(self.latest([*rows, sum2]))
        self.assertIsNone(self.latest([human, call1, call2, res2, b1, att1, sum1]))
        for bad_cwd in ("/project2", "/project/../other", "/other/project"):
            with self.subTest(bad_cwd=bad_cwd):
                tampered = list(rows)
                tampered[9] = dict(sum1, cwd=bad_cwd)
                self.assertIsNone(self.latest(tampered))


if __name__ == '__main__':
    unittest.main()
