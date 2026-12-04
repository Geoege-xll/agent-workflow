# Requirements Markdown delivery and retained prototype navigation

Use one Markdown document for formal Full review. Before approval, the PM may keep it in this request's draft area. Update the same original as scope, material solution choices and concrete pages are confirmed. Save the recoverable current content before dispatching dependent design or implementation. Update an existing topic in place. Execution-only work or a conformance fix may use an existing request handoff that can be retrieved across sessions. Save a Light document only when recovery or handoff requires it, or the user explicitly requests it. See the [plan lifecycle](../../xy-workflow/references/plan-lifecycle.md) for ownership.

Requirements/plan Markdown-to-HTML generation has been retired. Its Python module, renderer bundle,
licenses and helper entry have been removed from current source and packages. Current planning, review,
dispatch and QA use Markdown and must not require a same-name HTML file or current HTML hash. The
workflow needs no Node runtime for plan delivery. Prototype design, concrete HTML pages, prototype
verification, dependency fingerprints and user visual approval remain required wherever applicable.

## Current source and prototype coverage

For a prototype binding, the approval source must be under the adapter's configured `docs.plans`. Prefer an existing topic matching the pages and currently applicable requirements. Keep the actual approval source and original Markdown. Continue to verify the pages, scope, dependency fingerprints and visual approval. Describe this iteration's requirements separately from the last accepted version and behavior. An ordinary PROJECT directory entry may link to a topic in progress. Acceptance claims require real evidence. Retain the prior baseline even when the current goal is cancelled.

Use stable REQ IDs and ordinary links for prototype coverage. The design Agent returns concrete pages
and actual state anchors in the existing handoff; PM writes them into the same Markdown. For default
paths, a link may be `[Editor error](../standards/prototype/editor.html#error-state)`. Check only actual
scoped references, without preloading the whole prototype tree or adding a mapping report/independent
prototype QA. Requirement fingerprints, prototype dependency fingerprints, visual approval and production
QA retain their separate responsibilities. The implementer reads the complete current self-contained Task Pack. The PM supplies the source of the full requirements Markdown and specifies REQ IDs, sections and necessary dependencies in the pack. Follow the [controlled reading rules](../../xy-workflow/references/runtime-records.md#read-required-long-documents-completely).

If the same draft retains historical requirements, place exactly one `### 当前有效需求` directly under `## 需求与验收` before creating a new prototype review. Start each definition with a stable REQ ID, for example `- **REQ-001** 可验证行为`. It may appear at the start of a line, in a list item, in the first table column or in a subordinate heading. The next heading at the same or a higher level ends the current scope. Put historical definitions under other headings. Prose references, other sections, fenced examples and HTML comments are excluded from the new review catalog. Duplicate or misplaced visible markers, or the absence of a valid definition, cause selected-plan validation and new review capture to fail explicitly. Unmarked plans keep their existing extraction rules. Update only the current topic as necessary. Review identity still binds the complete original Markdown bytes. Published snapshots retain their registered catalog. Verification against the current source must still match the full source fingerprint.

A requirements-bound prototype page declares the canonical Markdown in `body[data-prototype-plan-source]`
and has one Markdown link in its unique `nav.prototype-requirement-links`. An existing same-name historical
HTML link is optional. Both kinds require their safe actual file, `target="_blank"` and `rel` containing
`noopener`; they remain document navigation rather than render dependencies. Old HTML records, engine
identities and source hashes cannot block Markdown edits. An unlinked old HTML is not read. Preserve
canonical paths, project boundaries, safe single-link regular-file reads and concurrent-input rejection.
Do not bulk-edit historical prototypes merely to remove their retained HTML links.

## Explicit project adapter and retained material

Use the exact project adapter selected during project inspection and task initialization. Pass that same
project-relative path through the prototype validator's `--adapter` option and its API's `adapter` argument;
do not independently search or prefer `.awf/project.yaml`, `project.yaml` by precedence.
Multiple adapters require an explicit selection. The configured `docs.plans` and `docs.standards_root` both
come from that selected adapter, including custom document roots. Plugin helpers retain the actual physical
plugin/project boundary.

Existing plan HTML, original Markdown, prototype HTML, design standards and project information remain
historical or active project material according to their existing role. Removing the generation chain does
not authorize deletion, renaming, regeneration or bulk conversion of those files. Historical HTML has no
current editing authority and grants no acceptance or approval. Its optional prototype navigation link
continues to require a safe actual file and concurrent-input verification through the shared
`lib/documents/safe_documents.py` primitives.
