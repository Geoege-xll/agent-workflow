---
name: xy-task-assessment
description: For the main PM session only. Clarify requirements, stress-test or assess a proposal when explicitly asked, and assess authorized implementation before choosing Small, Light or Full. Trace consumers, independently verifiable outcomes, write ownership and dependencies.
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-task-assessment

Treat “这个方案怎么样” as discussion. “采用方案 C” resolves the choice only, unless the surrounding request already authorizes implementation. With one unambiguous approved scope, “按刚才的方案开始开发” starts it. For “这个也一起做”, identify the additional scope and confirm only unresolved decisions.

Choose the route from what the user asked to receive in this request. Ordinary discussion stays in the conversation. Explicit requests to clarify requirements, stress-test or assess a proposal use this Skill for advice and preliminary work splits. Once the user authorizes implementation, use this Skill to assess the work and classify it under `product/WORKFLOW.md#4-task-classification`. Prototype-only work and execution of an agreed release keep their own entries. Delegate specialist analysis and proposals through [read-only consultation](../xy-workflow/references/dispatch.md#read-only-design-consultation). For visual style or interaction assessment, assign `xy-uiux` with `xy-ui-design` and prioritize `xy-impeccable` for visual refinement. Route an independent quality audit to the [standalone audit branch](../xy-workflow/SKILL.md#standalone-read-only-audit), which requires native read-only dispatch even for one bounded stream unless the user expressly assigns compatible audit work to the PM personally.

On Codex and Claude Code use [session inception](../xy-workflow/references/requirements-confirmation.md#session-inception) before starting new work or changing its scope. Combine the goal, boundaries, solution, affected work, conflicts, prototype route and acceptance into one project inception confirmation (`立项确认`). Reuse the user's explicit matching instruction and prior decisions. Ask only for unresolved choices. For UI changes offer prototype then development, direct development or prototype only. Skip prototype questions for non-UI scope. Discussion and rejection leave tasks and reservations unchanged.

## Clarify material decisions

1. State the requested outcome and what would make it acceptable. Check discoverable facts first using current, accessible project evidence and answers the user has already given. Distinguish established facts from missing evidence and from decisions the user owns. When the assessment needs substantive read-only investigation or test execution, use the authorized native dispatch route. A discussion request does not authorize implementation consultation, a Writer, or substantive audit work outside its scope.
2. Follow the dependencies between decisions. Ask the decisions that can be answered independently in the same round. Defer a question whose answer depends on a pending choice until that choice is settled. For each material tradeoff, explain the available options, the recommendation and its consequences for scope, behavior or acceptance. If the facts and existing answers already settle the boundary, proceed without an interview. Even when both choices would be Full, clarify an unresolved outcome or acceptance boundary.
3. In an explicit assessment, give the reasoning, recommended order, observable checks and preliminary work split that current facts support. Surface any undecided permission or destructive cleanup boundary and say which work depends on it. End with advice or the outstanding decisions while the request is discussion-only. Agreement on the proposal or its split settles the item discussed. Implementation starts only on an explicit commission for the current request, subject to the applicable confirmations in `product/WORKFLOW.md#business-confirmation-policy`.

## Assess authorized implementation from project evidence

1. Reuse the current request's established scope, decisions and acceptance. State who will get what observable result and how to verify it. Trace the current entry point to its actual consumers, the places that need to change, and the command or operation that demonstrates the outcome. Cite the minimum relevant paths, symbols or verified contracts. If evidence is unavailable, name the judgment it affects. If a material user decision is still missing, apply the clarification steps only to that decision. Keep the existing solution and page confirmations.
2. Group the work into independently acceptable results. For each, name the exact write scope and owner, the prerequisite output and its producer when applicable, and the command or operation and expected result. Keep implementation and verification together. If the other work were deferred and a shared entry point were unmodified, could this result still be demonstrated through its real consumer? Keep separately verifiable work independent, assign the shared entry point to one writer and verify integration. Otherwise identify the specific missing output and the condition under which its consumer can start. Give one implementer both consumers when the changes belong to the same implementation.
3. Check candidate work pairs for prerequisite outputs, overlapping writes, shared mutable state and semantic conflicts, including conflicts across different files. With separately verifiable results, sufficient existing contracts and no conflict, start eligible work concurrently even under the same role. Shared read-only inputs require no wait. Give each shared write one owner. Capacity limits affect dispatch order only. Directory structure, client count and estimated effort do not establish independence.
4. Reassess only judgments affected by a new requirement or new facts. Reuse still-valid scope, decisions and evidence. If the change affects authorization or a confirmation, follow the existing revision procedure for the dependent work.

For an `xy-uiux` assignment, state in the current task goal or acceptance which design judgments the Agent needs to make or which approved instructions it needs to execute. The task guides [design method selection for xy-uiux](../xy-workflow/references/skill-selection.md#design-method-selection-for-xy-uiux).

For additions to an active Full request, identify changed decisions, affected consumers and any
independently verifiable work. Preserve unaffected confirmations and the frozen review. Route
approved independent additions through the [existing graph](../xy-workflow/references/implementation-and-qa.md#correct-task-splits-and-dependencies)
while eligible groups go to the same independent Reviewer. Retain final integrated acceptance.

For multiple clients or build targets, open each target's **current** build command. Trace it to the scripts that read configuration and write artifacts, and to the application entry points that consume those artifacts. Determine whether a change confined to each target can be verified independently. Assign one writer to any new shared configuration or tooling. Make it a prerequisite for a target only when the current code or agreed delivery contract requires that target to consume its output first. If two commands actually call the same producer, assign one writer to that producer and verify both consumers.

## Hand off the assessment

For **Small**, use the precise current instruction to start and deliver a single bounded result with the check appropriate to the change. Preserve role and write authority. If managed dispatch applies, pass the existing Light single-task pack and follow its applicable gates and checks. Keep the same two user-facing steps.

For **Light**, summarize the deliverable, actual consumers, reason the impact is localized and method of acceptance in one sentence. Pass it to the existing single Task Pack. One implementation result can have several verification commands. Use Full for multiple implementation results that can land separately and each have observable acceptance, even if they need the same engineering role or ultimately share a release, test or integration entry point.

For **Full**, pass the same assessment to `xy-plan`. In the current session, the PM retains the goal, scope and exclusions, actual consumers, key constraints and classification rationale, plus each deliverable's outcome, write owner and observable acceptance. List the work that can start together, the single owner of each shared write, and the specific inputs that require a wait and who produces them. Explain why if there is only one writable task. Include risks and recovery requirements for data, permissions, migration or rollback where relevant. Record answers to material questions, choices awaiting solution confirmation and the work they affect. Use these findings directly in the plan's work groups, inputs, outputs, acceptance and sequencing. No separate assessment file or interview transcript is needed.

The corresponding native role investigates, implements and self-checks both Light and Full work. Assign integration checks to an implementation owner. The PM coordinates and checks evidence. On failure keep existing protections, diagnose, retry or report the blocker. Never delegate implementation or testing to the PM. Retain prior task evidence for historical verification under `product/WORKFLOW.md#implementation-ownership`.

Reuse still-valid decisions about scope, solution and pages for the same request. On Codex and Claude Code, use `read session-view` to distinguish an added outcome from a revision to active work. Present one scope through `write session-propose` and apply the matching native instruction through `write session-authorize`. For both writes use one single-quoted JSON argument on Claude and JSON stdin on Codex. Recheck dependencies, live capacity and shared write protection before dispatch. Keep blocked work in this session, continue unrelated work, and reassess on a new message or completion event. If a split changes authority, recheck the affected revision before assigning it.

### Dispatch

Use the [verified native role](../xy-workflow/references/dispatch.md#session-handoff)
and preserve independent review. Recheck the affected decisions when splitting a task.
