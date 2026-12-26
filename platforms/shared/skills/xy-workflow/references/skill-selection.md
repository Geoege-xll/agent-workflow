# On-demand Skill selection

This is the single shared Skill-selection policy for every Agent on Codex, Claude Code and
Antigravity: the PM, all implementation roles, `xy-uiux`, each `xy-qa` reviewer, and consumers
of `xy-plan` or another workflow Skill. Apply it before selecting or using a Skill. It adds no
workflow stage, approval, role, delegation right or required inventory.

## Select from the actual task

Select `xy-task-assessment` only in the main PM session, for explicitly requested clarification, proposal
stress-testing or assessment, and before classifying authorized implementation. Ordinary discussion follows
the conversation-only route. The PM owns Small, Light and Full classification, task splits, dependencies and
native dispatch. Workers and `xy-qa` can provide technical facts or verification evidence for the assessment
within their current bound Task Packs.

1. Start with current explicit user instructions, the complete current Task Pack, actual repository
   stack, role responsibilities, applicable standards and the evidence gap to solve. Follow explicit
   higher-priority requirements and genuinely required Task Pack dependencies. Otherwise select a
   Skill only when it helps resolve the current technical risk or knowledge/evidence gap; reliable
   established project patterns or pure business-logic changes may need no supplemental Skill.
2. Narrow candidates using names and descriptions already exposed by the host. Built-in role
   recommendations are candidates, not mandatory selection or a closed whitelist. User-level,
   project-level and other-plugin Skills actually available in the current host may also be selected
   when they serve the authorized task.
   Do not enumerate personal Skill directories, scan every installed package, or preload every Skill.
3. Before use, read the complete selected `SKILL.md`. Use the reading mechanism for that source and the reference scope specified by the applicable Skill branch. Read explicitly required full references in full. For targeted references, read the selected sections or clauses and their necessary dependencies. A catalog description or a name
   alone is not the Skill body. Once selected, follow its applicable instructions; mandatory wording
   inside an unselected vendor Skill does not itself require selecting that Skill. Reuse unchanged
   text already fully available in the same instance under WORKFLOW's complete-reading policy;
   restore missing or changed required content.
4. Resolve the actual source before invoking it. Selected packaged recommendations use this verified
   plugin's qualified adapter or physical resource. Follow its packaged canonical source and vendor lock
   when applicable. A host-exposed same-named user/project/other-plugin Skill is a distinct source;
   never silently substitute it, mix its references/runtime with the packaged source, or call an
   unknown global name/latest release.
   Return unresolved same-name ambiguity or conflicting instructions to the PM.

When reading several selected Skills, use the physical entries supplied by the host, one at a time. Return one page of one file per tool response. Allow enough output for content and metadata, so a combined `cat` or batched parallel result does not truncate several files at once. Track progress by physical path, content SHA and contiguous range. If a page is truncated, resume at the end of the last complete page of that file with a smaller page size. Reuse confirmed parts of other files still available in the same instance. Independent instances each complete their own reads. See [reading required long documents in full](runtime-records.md#read-required-long-documents-completely) for paging commands and EOF checks for this package's discovery entries.

## Required and supplemental Skills

`task.required_skills` contains only Skills genuinely indispensable to completing the current task,
not an inventory or an automatic copy of packaged recommendations. Invoke every required entry for
its applicable phase; unavailable or unresolved required Skills block that phase and must be reported
to the PM. A role's static resource binding alone does
not prove that its adapter/canonical text was read or that a command ran.

Within current responsibilities, each Agent may choose additional relevant Skills without asking
the PM to enumerate or approve an installed inventory. An unavailable optional Skill alone does not
block the base workflow: report the actual limitation and any uncovered required evidence. If an
explicit higher-priority requirement, required selected-Skill instruction or actual acceptance cannot
be met, return that specific blocker rather than treating the Skill as optional. Do not silently install, update or globally
configure Skills, tools or runtimes to fill a gap. Any such operation retains its existing user
authorization, host permission and dependency requirements.

## Recommended Web, Apple and mobile UI candidates

- For HTML/CSS/client-side JavaScript implementation or review with relevant Web API, compatibility
  or implementation uncertainty, consider `xy-web-guidance` to resolve that gap. The presence of Web
  files alone does not require loading it or querying guidance; established reliable project solutions
  and pure business-logic changes may proceed without it. When selected, follow its complete canonical
  read and fixed-runtime query instructions. Respect the repository's actual browser
  support policy and provide compatible fallbacks when required; guidance does not change approved
  UI authority or authorize dependency/browser-target upgrades. Backend, infrastructure and pure
  renames do not trigger an unconditional Web query. `xy-desktop` or `xy-uiux` may load it for an
  actual Web surface while retaining their original owner and prototype boundaries. Production browser
  evidence follows the existing project-test and `xy-playwright` policy.
- For SwiftUI work with an actual platform/API, state, layout or compatibility knowledge gap,
  consider `xy-apple-guidance`; SwiftUI files alone do not require loading it. Established reliable
  project solutions and pure business-logic changes may proceed without it. When selected, first
  resolve the local Apple-official SwiftUI Specialist.
  Use What's New guidance only for relevant new-API or migration work. Check and read the actual
  local source through the adapter's read-only resolver; missing local resources are reported, not
  replaced by automatically installed third-party mirrors. Relevant host-exposed concurrency,
  SwiftData or performance Skills may supplement it on demand. Do not impose Swift 6.2, replace
  UIKit with SwiftUI, change architecture or raise the minimum OS without current task authority.
- For design, implementation or read-only review of iOS, iPadOS or Android native UI or a WeChat
  Mini Program, consider `xy-mobile-ui` when the affected behavior raises a question about safe
  areas or insets, the keyboard, navigation or Back, state and lifecycle, or accessibility.
  Identify the target from the current Task Pack even when the prototype is delivered in HTML.
  Ordinary Web surfaces (including mobile H5), desktop surfaces and pure business logic do not
  qualify. For embedded H5, this candidate applies only to affected native or Mini Program host
  interactions. WeChat Mini Program behavior uses evidence from its host runtime and tooling.
  Read the shared mobile rules and relevant platform references from the same verified physical
  plugin root using the Skill's instructions. Continue to use applicable project standards and the
  established design, implementation and QA branches. SwiftUI-specific gaps may still need
  `xy-apple-guidance`; neither recommendation authorizes a framework change, a newer API requirement
  or a target upgrade.

After selecting the relevant entry, use the verified physical plugin root and its existing Python
selector for each independent call; these are conditional examples, not an every-task checklist:

```text
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py selected-skills read modern-web-guidance
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py xy-web-guidance -- search '<task-specific query>'
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py xy-web-guidance -- retrieve '<selected ids>'
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py xy-web-guidance -- list
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py apple-skills check
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py apple-skills read --skill swiftui-specialist --resource SKILL.md --expect-source-sha256 <source_sha256-from-check> --offset 0 --length 16000
```

The modern Web `search`, `retrieve` and `list` use the fixed packaged runtime/data offline and require
an existing Node 22+; do not run upstream npm/npx installation instructions or enable telemetry/log
files. The adapter's `doctor` only diagnoses readiness. Read the chosen guides, not every guide.
Apple `check` reports actual local source/version/build and resource fingerprints; follow `read`'s
offset/length continuation to read the complete selected Skill and required references, preserving
`--expect-source-sha256` from that check. Use `swiftui-whats-new-27` only when its subject applies.
If an explicit local developer directory is needed, use the same `--developer-dir <absolute-path>`
for check and read; do not change system Xcode selection or launch/export Xcode to manufacture resources.
Changed source fingerprints require a fresh check rather than combining bytes from different sources.

## Design method selection for xy-uiux

Use `xy-ui-design` for every read-only UI assessment. Prioritize `xy-impeccable` for
visual polish, typography, spacing and hierarchy. Use `xy-apple-guidance` for relevant Apple
platform questions. For missing production runtime evidence, coordinate the owning technical
role through the PM, using `xy-playwright` or `agent-desktop` only within authorized checks.
Label source-based inferences separately from observed rendering. Use `xy-prototype-verify`
when creating prototypes.

When the assessed task asks `xy-uiux` to make a design judgment, it must use at least one of the two bundled design resources for that judgment. Choose based on the actual questions in the current Task Pack and follow the approved requirements, project standards and applicable platform rules.

| Question in the current task | Resource to use |
| --- | --- |
| Establish or revise visual direction, layout, information hierarchy or interaction | Use [Impeccable](#impeccable-design-guidance) and read the applicable references. |
| Resolve one specific chart, UX, typography, color or style question within an established direction | Run one [UI UX Pro Max topic query](#design-topic-query). |
| Set the design direction and resolve a separate topic question | Use both. Use [Impeccable](#impeccable-design-guidance) for the direction and [query one topic](#design-topic-query) for the specific question. |

For execution-only work, such as applying approved copy or redelivering a verified prototype, use the approved instructions directly. When a resource is used, identify it and say which judgment it informed in the existing handoff to the PM. If a needed reference is unavailable or a focused query yields no applicable guidance after refinement, report the affected question and the evidence gap to the PM.

## Impeccable design guidance

For bound prototype Writers, the PM forwards `instructions.design_resource_env`
from the current binding. If the native directory variable is missing, use that exact
name and value only for each `selected-skills read` invocation, including pagination.
Stop on conflicting values. Never export it globally, infer a directory, share the PM
session record or request broader access.

When a consultation lacks the host data directory or cannot run the paged reader,
read the pinned Impeccable original and applicable Markdown references directly
from this physical package with Codex cat or sed, or Claude Read. Read every line.
Do not switch sources on a digest conflict. PM summaries and forwarded text cannot
replace the consultant's own reads. Report missing or inconsistent resources.

`xy-uiux`, `xy-web`, `xy-apple`, `xy-android`, `xy-desktop` and `xy-qa` can use these offline references within an authorized UI design, implementation or review task. For design judgments assigned to `xy-uiux`, apply [its design method selection rule](#design-method-selection-for-xy-uiux). For implementation and independent QA, load a reference only for a specific question left open by the approved design, project standards and applicable platform guidance.

Select `xy-impeccable` when the gap concerns a design method, such as information hierarchy, layout or interaction. Read the entry and only the applicable references. Establish the page type and information density first. Follow the product's existing hierarchy, components and density for compact apps, consoles and settings pages. Writers apply the guidance within the approved design and owned paths. QA may consult it as a read-only reference for a specific review question and bases findings on approved design authority, project requirements and runtime evidence.

The upstream original resides outside discovery at `third_party/selected-skills/impeccable/plugin/skills/impeccable/SKILL.md` under this physical plugin root. Once selected, use the paged read entry from the same root. Each `read` verifies the current managed file and necessary sources. Run the package-wide `selected-skills check` separately when explicitly diagnosing it.

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" selected-skills read xy-impeccable --offset 0 --length 12000
```

Read every page's complete `content`. Continue from the returned UTF-8 byte position `next_offset`. Check that `path`, `sha256` and `total_bytes` stay the same until `eof` is true and all bytes have been covered. If output is truncated, resume from the unread position with a smaller page. For an applicable reference linked from the original, add `--reference reference/layout.md` to the same command, substituting the required `reference/*.md` relative path, and use the same paging contract. For a new surface, consider `reference/new-work.md`; for design details, `reference/craft-floor.md`. An existing design system remains authoritative where used. Report the affected work to the PM if a required source is missing, damaged or incompletely read.

For `reference/layout.md`, a shared reference under `~/.xy-workflow/skills/impeccable/` may be reused if it matches the current plugin version, pinned upstream commit and complete resource digest. On each page, `read --reference reference/layout.md` checks the release source, lock and actual bytes before selecting the shared file. The returned `path` remains the original logical path. `storage` identifies the physical source and group digest for that page. If the shared group is absent, read the original in the same physical package. Discovery and ordinary reads create no directory. Report an error for a conflicting or damaged shared group. Other references and the full `SKILL.md` still come from the original physical package.

To locate or prepare this pinned group, call the same physical package. Only a preparation entry authorized by the current host may publish it.

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" selected-skills shared-reference locate
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" selected-skills shared-reference provision
```

This entry reads only the packaged Markdown. Treat engines, downloads, hooks, screenshots, browser, background and delegation steps in the upstream Setup, command tables and references as source context. Use the product context, design standards and authorized tools already available for the task. For prototypes and `standards_only`, preserve the existing static prototype checks, screenshot ban and role permissions.

## Design topic query

UI UX Pro Max supports an offline query of one topic for a specific unresolved question in the current UI task. Use the same role and task scope as [Impeccable design guidance](#impeccable-design-guidance). A focused topic query can be used on its own. Do not preload the corpus, search automatically for an ordinary task or use the query as a fallback for a missing or failed design method.

Call from the current physical plugin root. For a Chinese request, distill the question into specific English keywords used by the upstream corpus. For example, to choose a chart for refund rate over time:

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" selected-skills query chart "trend over time time series refund rate" --max-results 2
```

Choose the topic and keywords for the actual question. Examples include `form validation errors` or `keyboard focus` for `ux`, `editorial magazine` for `typography`, `healthcare clinic` for `color`, and `minimalism` for `style`. The optional `--max-results` defaults to 3 and accepts 1–20. Choose entries from the JSON `results` that fit the constraints. Retain `source.path` and the commit for verification. Refine or rephrase keywords after an empty result. Assess suggestions, related terms and code examples against the project. A query reads one topic. It does not generate or persist a design system, install fonts, open links or start services.

## Desktop verification

`xy-desktop` and `xy-qa` use native project tests and existing valid runtime evidence first. Select the packaged upstream `agent-desktop` only if a real production desktop capability still lacks evidence and the app, data, operations and host permissions match the authorized scope. Use `xy-playwright` rules for browser interactions and evidence from the corresponding host for mobile. Preserve the prototype automation boundary, screenshot ban and read-only QA scope. Broad triggers and examples in the upstream description apply only within the current authorization.

Once selected, read the complete `skills/agent-desktop/SKILL.md` from the same physical plugin root. The initial release includes a macOS runtime. Verify the packaged resource for the selected architecture with `source_pack.py resource`, then run the upstream CLI directly by its absolute path:

```text
"<plugin-root>/third_party/selected-skills/agent-desktop/runtime/macos/<arm64-or-x86_64>/agent-desktop" status
"<plugin-root>/third_party/selected-skills/agent-desktop/runtime/macos/<arm64-or-x86_64>/agent-desktop" skills get platform
```

Select `arm64` or `x86_64` for the actual runtime. The CLI uses the helper in its own directory. Use the same absolute path for subsequent commands and read the upstream references applicable to the operation. Check the platform, permissions and supported surfaces with `status`. Report the corresponding evidence gap for missing resources, denied permissions or unsupported platforms. Do not fall back to a global command of the same name, automatic installation or changing permissions.

Limit access to isolated test apps and data, or to the apps, windows and data the user explicitly authorized. By default, do not read the private desktop or automatically perform destructive actions. Before acting, verify the app, window, control and business object name, including the target row label, in the current view. Use a fresh ref that uniquely identifies the target. Refresh it when the interface changes. If the target is ambiguous or the ref expires, read the view again before acting. If the result is uncertain, check the state before following upstream delivery and retry rules to avoid duplicate submission. Read back the same object after the action and check its expected state. When verifying adjacent items, also confirm they were not changed accidentally. Prefer semantic actions. Physical input requires explicit user authorization and host permission. QA gathers only authorized read-only evidence and sends verification requiring a write or submission back to the PM. Record resource verification, commands actually run and GUI results separately. Only a readback from the actual app establishes runtime evidence for that interaction.

## Authority and evidence stay with their existing owners

Skills provide methods and evidence within existing authorization. They do not expand exact
`owned_paths`, roles, network/tool permissions, native dispatch authority or read-only QA scope;
do not propagate upstream hooks or allowed-tools as new permissions. Preserve the existing
request-scoped decision policy in `product/WORKFLOW.md#business-confirmation-policy`, applicable prototype choice, fresh/handoff_only instances,
and one independent reviewer per QA task. External workflows never replace or wrap this control plane.
Loading Web guidance does not authorize prototype browser automation or screenshots; Apple official
guidance does not replace destination-specific build/test, signing or release evidence.

In the existing handoff, state the actual Skill source (qualified name or physical path and known
version/fingerprint), purpose/scope and any relevant conflict or limitation. Distinguish complete
Skill reading, successful actual CLI/query execution and observed host-model adoption: none proves
the next. Report commands, exit codes and resolvable full logs only for work actually executed;
do not create a second Skill registry, approval record, evidence stage or QA process.
