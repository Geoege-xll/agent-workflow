---
name: xy-ui-design
description: "For xy-uiux to assess UI quality read-only, design high-fidelity interactive HTML prototypes in prototype mode or maintain authorized design standards in standards_only mode; production implementation and QA consume applicable rules only under existing design authority, without creating prototypes or gaining write authority."
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-ui-design

Determine whether the user requested design standards, a prototype or production work before selecting references. Preserve approved tokens and interactions. Consult supplemental design methods only for unresolved decisions.

## Usage Boundaries

Relative links navigate the discovered Skill. When resolving with `source_pack.py resource` or paging with `helper` and `lib/documents/context_read.py`, use canonical paths in the verified package, such as `platforms/shared/skills/xy-ui-design/references/design-quality.md`. For Skill activation and evidence, follow the bound file paths. When you use a supplemental built-in Skill, read its full entry in a separate call from the same verified package at `skills/<name>/SKILL.md`. In a source checkout use the corresponding source entry. Reading a shared reference or source copy alone cannot establish a packaged Skill read.

Follow the current Task Pack, applicable project standards, and the permanent responsibilities of
`xy-uiux`. Loading this Skill does not grant write authority or change the task level, implementer,
user's prototype choice, UI-Conformance, approvals, or the single independent QA route. The PM's
selected `design_mode` determines the applicable stage; preloading does not require every branch.

For a commissioned UI assessment, inspect the approved inputs read-only. Distinguish source inferences from actual rendered evidence. For visual refinement apply [design method selection](../xy-workflow/references/skill-selection.md#design-method-selection-for-xy-uiux). Ask the PM to coordinate technical evidence as needed. Return them to the PM for one proposal. Start making pages only after receiving the formal design Task Pack with confirmed scope and the behavior those pages depend on. In the original design handoff, map REQ items to concrete HTML and corresponding state anchors so the PM can update the original requirements topic. Return new behavior, such as permissions or failure recovery, to the PM first.

- `prototype`: Work only within the currently authorized required-prototype scope and deliver
  stable, build-free, directly openable, high-fidelity interactive HTML. Early wireframes serve only
  IA and option comparison; they cannot be the final prototype.
- `standards_only`: Maintain only the precisely authorized design-standard leaves under the existing
  `xy-workflow/references/design-standards.md`; do not write HTML/CSS, run prototype verification,
  or request visual approval.
- Production implementation and QA: Read and consume only the currently adopted design authority
  and applicable professional rules. Do not use this Skill to change design direction, expand
  owned_paths, or restore prototype gates for waived/UI-Conformance work.

<a id="生产实现与-qa-只读入口"></a>

## Production implementation and read-only QA

Production implementation takes its scope from the current Writer pack. QA derives acceptance items from each Writer projection in `reviewed_ui_changes` or the authorized design standards diff. Locate the corresponding anchors, rule IDs and fingerprints in the current approval authority and project standards index. Then check applicable original clauses below. Reuse fully read and available sources of the same version. Complete full-source reads where the access mode requires them.

- For baselines, colors and tokens, platform constraints, typography or accessibility, locate relevant headings or IDs in the [foundation rules](references/foundations-rules.md).
- For component reuse, dialogs, segmented controls, state feedback or responsive layout, locate applicable [component and interaction rules](references/components-rules.md).
- For cross-page consistency, content hierarchy or recovery from interruption, locate the relevant baseline, visual or component sections in [design quality](references/design-quality.md). Trace actual changes to states, call sites and project design authority. Examples do not limit applicable rules.
- For a specific question left open by these sources, consult the shared [design guidance](../xy-workflow/references/skill-selection.md#impeccable-design-guidance) or [query one topic](../xy-workflow/references/skill-selection.md#design-topic-query) as needed. Keep implementation and review within the current approved design authority.

<!-- workflow-contract: references/foundations-rules.md -->
<!-- workflow-contract: references/components-rules.md -->
<!-- workflow-contract: references/design-quality.md -->

## Design Agent authoring and delivery

`xy-uiux` reads the design analysis, refinement, self-check and delivery clauses in design quality for the authorized mode. Follow [design method selection for xy-uiux](../xy-workflow/references/skill-selection.md#design-method-selection-for-xy-uiux) for the assessed task, and include any design guidance used in the existing handoff. Combine applicable foundation and component rules, actual links from the project index and analysis of relevant pages. Prioritize approved requirements and project rules and check actual values and mappings when needed.

Use the [prototype canvas](references/prototype-canvas.md) and official page template for new prototypes. Verify concrete pages under the [static verification contract](../xy-prototype-verify/SKILL.md). Antigravity delivers concrete HTML directly. In Codex and Claude Code sessions the isolated designer hands off HTML to the PM. The PM runs [managed preparation](../xy-workflow/references/closeout.md#prototype-visual-acceptance) in the original project before visual review. The [feedback contract](references/prototype-feedback.md) describes the shared tools and feedback formats. Do not generate, save, attach, or present screenshots. Do not automate prototype browser operations by default. Apply only the existing verification contract’s exceptions for an explicit user request or diagnosis of a specific failure.

<!-- workflow-contract: references/prototype-canvas.md -->
