---
name: xy-code-standards
description: "When writing, refactoring or reviewing code read-only, combine built-in engineering rules, project-specific standards, actual callers and existing contracts to choose the smallest complete change or report evidence-backed findings; supports quality judgment without replacing project standards, task authorization or verification procedures."
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-code-standards

Identify the changed module and its callers first. Apply shared rules plus only the applicable language, framework and boundary checks. Cite the concrete rule and affected path for each blocking finding.

Use current user authorization, the existing Task Pack and applicable rules as the basis. The single source
of general engineering text is the [built-in engineering rules](references/rules.md); read applicable clauses
for the actual task. Projects add only approved specific standards, and read a project index only when it exists.
Fully bind current sources, rule IDs and fingerprints. This Skill adds no planning, dispatch, prototype,
approval, QA or record stage.

<!-- workflow-contract: references/rules.md -->

## Read-only review and evidence

Before implementation use the [bound project reading](../xy-workflow/references/runtime-records.md#project-standards-reading) for an indexed project. Retain selected original clauses, verify exceptions and report omissions before editing.

Map each acceptance item to actual changed paths and affected callers. Use [engineering rule](references/rules.md) headings, rule IDs and project-specific standards to locate applicable clauses, and independently check for omissions in the pack. Reuse applicable text already read from the current source version; use headings or targeted searches to locate any missing sections. Read complete clauses, conditions, exceptions and cross-references. If applicability or section boundaries remain unclear, read the full reference. Ground conclusions in current source or verifiable logs. Read sources in full whenever the contract requires it. Select architecture, language and design-pattern examples for the specific question below.

For repeated links to `references/rules.md` from QA, architecture or language examples, return to the applicable rule ID or heading in that same source; a link does not require restarting the entire file. Track coverage by canonical source path, current fingerprint and complete section or clause. Search the current headings and rule IDs independently for applicable omissions before reusing coverage. A matching heading or an earlier verdict alone is not evidence that its text was read. If the fingerprint, scope or applicability changes, read the affected clauses and dependencies again; if uncertain, read the full reference. Machine fingerprinting or catalog enumeration does not replace the Agent reading applicable original text. Required Skill entries remain full reads in their own calls.

Read-only review does not write code. Findings include a concrete location, trigger, actual impact and supporting
evidence. Distinguish proven defects, evidence gaps and design preferences; naming, line counts or missing evidence
for a platform alone do not establish incorrect behavior. Implementation/review retain the existing verification
contract: reuse still-valid coverage and fill only real gaps. Do not expand static checks or test-double results
into claims about real consumers, other platforms or product quality. Implementation delivery still follows
the applicable `xy-build-verify` branch.

## Read by actual boundary

For ordinary references, independent, already-authorized read-only operations may share one round; inspect every result separately. Keep dependent reads sequential and retain all tool restrictions. This does not combine activation, required Skill entry reads or acceptance-command native receipts.

The relative links below navigate within the discovered Skill. When using the plugin's `source_pack.py resource` or paging through `context_read.py` with `helper`, read from the verified package using paths starting with `platforms/shared/skills/xy-code-standards/references/`, such as `platforms/shared/skills/xy-code-standards/references/architecture.md`.

- When writing or refactoring code, use [Choose implementation from facts](references/architecture.md#choose-implementation-from-facts).
- For responsibility boundaries, dependency direction, public encapsulation or compatible migration, consult [architecture and incremental evolution](references/architecture.md).
- When deciding whether a pattern fits the problem, consult [design pattern examples](references/design-patterns.md).
- For idioms supported by the actual language, framework and versions, consult [Swift](references/swift.md), [Kotlin](references/kotlin.md), [Python](references/python.md) or [Go](references/go.md) as applicable.
- When a change/review involves external input, mutable state, resource lifecycles or durable publication,
  read only relevant parts of [boundary reasoning](references/boundary-reasoning.md); do not load every
  specialist topic for an ordinary local change.
- Read [sources and adoption boundaries](references/sources.md) only when maintaining this Skill,
  checking attribution or tracing tradeoffs; do not preload it for ordinary implementation/review.
