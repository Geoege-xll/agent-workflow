---
name: xy-prototype-verify
description: Use when a design Agent must statically validate concrete build-free HTML pages before user visual review, visual approval, or required-prototype production UI work.
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-prototype-verify

Check the selected page and its declared dependencies against the reviewed revision first. If any dependency changes, refresh the evidence before requesting visual approval. Static checks cannot supply human approval.

On Codex and Claude Code, distinguish Writer verification from PM delivery. The Writer
verifies the assigned sources in the bound workspace without preparing links or starting
a service. On a shared root, verify direct edits before delivery. The PM invokes [session preparation](../xy-workflow/references/closeout.md#prototype-visual-acceptance)
on the verified originals. The resulting managed entry can change HTML and fingerprints.
Use the final prepared fingerprints for visual approval and recheck the live review binding
at preview and confirmation. A static PASS alone never supplies a managed delivery.

The active concrete page and its in-page developer notes are the design
evidence. The verifier is read-only: it validates the stable workspace and returns deterministic
static evidence without creating metadata, reports, screenshots, or revision copies. The prototype
is a user-review artifact; this procedure is not a second visual reviewer or an automated UI test.

## Required checks

This procedure applies only to prototype-mode work. For `design_mode: standards_only`, return to
the PM's standard-maintenance task without running these checks, creating prototype files, or
requesting visual approval. A preloaded Skill is not a mandate to execute an inapplicable procedure.

1. Use the exact project adapter already selected for this task to resolve `docs.standards_root`, then derive its `prototype` child. The
   new project contains only concrete pages and necessary business styles:

   ```text
   docs/standards/prototype/prototype.css
   docs/standards/prototype/<stable-page>.html
   ```

2. For a managed Codex or Claude Code Writer, approve the static command for the
   assigned workspace before dispatch. For a shared Codex root use the physical validator
   invocation below **without** `--writer-copy`. For shared Claude use the exact
   `claude_prototype_prefix` from the PM's verified `read permissions` response
   instead of the Bash launcher and script prefix through `.`. Append the adapter's
   prototype directory. On both hosts the shared command ends in
   `--adapter <selected-project-adapter> --standalone --json --page <stable-page>.html`.
   It checks the actual page dependencies, including any existing managed entry.
   Only in a verified isolated copy use the complete command as shown:

   ```bash
   bash <physical-plugin-root>/lib/python_runtime.sh -I -B -X utf8 <physical-plugin-root>/lib/documents/validate_prototype_workspace.py . <docs.standards_root>/prototype --adapter <selected-project-adapter> --standalone --json --writer-copy --page <stable-page>.html
   ```

   Before reporting completion, compare a newly assigned `prototype.css` with the bound asset
   digest. Report a mismatch and stop. Leave existing project CSS untouched.
   Repeat `--page` for each approved page. The isolated check verifies the package and
   copy without PM data. Only the exact managed tag may lack its mount in the copy. Preserve it.
   The `writer_copy_only` result cannot authorize delivery. The PM checks the actual mount
   and fingerprints after preparation. For authorized standalone operation outside a managed
   PM or Writer session use the normal plugin validator:

   ```bash
   bash <physical-plugin-root>/lib/python_runtime.sh -B -X utf8 <physical-plugin-root>/plugins/source_pack.py \
     helper --project <physical-project-root> lib/documents/validate_prototype_workspace.py \
     . <docs.standards_root>/prototype --adapter <selected-project-adapter> \
     --standalone --json --page <stable-page>.html
   ```

   The packaged helper verifies the physical absolute project root and enters it before running the
   validator. With `--standalone`, pass `.` to anchor validation at that directory within the Antigravity sandbox.
   If an existing managed page references a tool cache the host cannot read, report the failed
   validation and preserve the source and managed files.
   Use `.awf/project.yaml` for the newly applied plugin adapter, or the explicitly selected existing
   `project.yaml`. Both may coexist; never choose again by precedence or create a root configuration as
   a fallback.
   Substitute the configured project-relative `docs.standards_root` path when it differs. A nonzero
   exit is FAIL. Do not weaken or bypass its path, dependency, structure, contract, or interaction
   checks. `--standalone` requires explicit concrete `--page` values and does not require index or
   prototype.css/js. Repeat `--page` for multiple scoped pages. Existing workspaces may retain
   `docs/standards/prototype/index.html`. For the strict legacy workspace check, replace `.` with the
   same physical absolute project root passed to `--project` and omit `--standalone`. The absolute root
   preserves the existing managed tool's project identity. The legacy check applies the index and local-tool checks below.
   New projects use the concrete-page check and keep the generic shell in the plugin.
   Keep the returned per-page fingerprints as internal evidence, not a user-facing JSON report.
3. Keep one initially collapsed `details.prototype-contract` per concrete page. Its first summary must read “开发说明”.
   Check only decided interactions that remain unclear after operating the prototype. Link existing rules to their original requirements Markdown section. Leave notes empty when no clarification is needed and return undecided behavior to the PM. Keep existing historical sections readable. Give important controls stable IDs. Each data-contract-for target, if present, must be unique and genuinely interactive.
   Preserve confirmed directory groups and verify that each actually registered page appears exactly once at its own level. Legacy pages with unknown provenance remain accessible.
   Native disclosure controls may map the stable ID of a `details` element's first direct-child `summary`
   to the interaction contract. Same-name tags in ordinary containers or a second summary do not count as
   executable disclosure controls. The index may group pages with native `details/summary` inside the single
   `nav#prototype-pages`; ordinary relative links to concrete pages remain the registration source.
   The index may directly host registered concrete pages through one `iframe#prototype-preview` with an
   accessible name. Static src must use the exact canonical local page name; prohibit srcdoc, external/
   out-of-bounds/unregistered targets, self-nesting and extra frames. The iframe still validates the actual
   concrete page and rendering-resource closure; the document-navigation exemption below does not apply,
   and product pages gain no frame permission. The production entry loads pages only through local workspace.js,
   derived from the single registered navigation. Before initialization, the iframe is hidden with no src;
   empty registration shows an explicit empty state. A static design entry without a controller still needs
   an explicit src pointing to a registered page. The index rejects meta refresh, arbitrary scripts and inline
   routing. These index/controller rules apply to existing legacy workspaces only. New projects
   keep workspace.css/js, feedback.css/js and page-shell.js in the plugin and derived review bundle.
   On Codex and Claude Code, prepare-delivery inserts only the fixed relative entry tag and prepares managed links and exact ignore entries. The offline subset is published once under xy-viewer/ in the configured prototype directory. Private review tools stay central. For both new and revised pages verify the actual file:// canvas, selected page and directory after preparation. Static success alone cannot certify delivery. After locating the original bytes, the in-memory HTTP response removes that exact tag and installs the bridge, without persisting copies of business HTML. Reject ordinary symlinks/hardlinks. Verify owner, version and digest for the managed-entry exception. Historical prepare retains its derived-bundle semantics.
   Shared feedback.css provides the outer panel and target highlight styles; it remains a real local dependency.
   Requirements-bound concrete pages declare the canonical Markdown path under configured plans with
   `body[data-prototype-plan-source]`, and provide exactly one `data-prototype-document="markdown"` link to that source in a
   single `nav.prototype-requirement-links`. One same-name historical HTML link marked
   `data-prototype-document="html"` is optional when that actual file exists. Each navigation link uses
   `target="_blank"` and `rel` containing `noopener`. Additional Markdown links must be cited by the
   primary plan. Developer notes may cite Markdown within the configured plans directory. Neither
   grants review authority. All other links and resources stay within the prototype root. Verify actual
   dialog entry and exit in the existing interaction review. Static checks bind external scripts but
   cannot infer delegated interactions from inline handlers. Leave unbound templates empty. The validator checks safe
   actual files, canonical target binding and concurrent replacement. It does not scan Markdown's reverse
   prototype links, require historical HTML freshness/records/renderer identities, or add documents to
   page-rendering dependencies. Requirements/plan Markdown-to-HTML generation is retired;
   old derived content cannot block Markdown revisions.
4. Confirm every changed prototype path is under the configured
   `docs.standards_root/prototype`, except a separately task-authorized design-standard leaf
   update under `docs.standards_root/DESIGN_*.md`. Reject revision-suffixed, dated, `final`, `new`, or
   task-scoped page copies.
5. Confirm each source page opens through `file://` with its real interactions and without a
   build, package installation, framework, router, external CDN, live API, database, account,
   credential, or real user data. Antigravity delivers concrete HTML directly after static verification of the original. It does not assemble a managed delivery shell or start a local HTTP review. On Codex and Claude Code, PM preparation runs prepare-delivery first and then verifies with trusted open. delivery_url/delivery_urls identify the concrete file HTML entry points with the full tools. An unprepared bare template is incomplete.
   Offline HTML must not start Python or discover random ports. When managed review is unavailable, the delivery owner reruns open with the same explicit parameters and provides new links. Keep credentials, machine paths and random ports out of project originals.
6. Use the same command's per-page dependency fingerprints, computed from the safe local transitive
   dependency closure defined by `product/WORKFLOW.md`. Do not reconstruct the algorithm in a separate
   script. To compare approved evidence, add `--expect <stable-page>.html=<approved-sha256>` for every
   scoped approved page. A mismatch exits nonzero and blocks use of the stale scoped approval.
   External, workspace-escaping, missing, dynamic, or unsupported dependencies are FAIL. Only the PM
   may carry non-material changes forward after the documented old/new-delta review and retained user
   approval; uncertain or material changes return to the existing scoped visual-confirmation step.
   The verifier never grants approval or decides visual equivalence.
7. The design Agent performs three self-checks in the same handoff: requirements coverage compares the concrete page behavior, developer notes and linked requirements with frozen requirements/acceptance; standards conformance checks applicable built-in
   rules and project-specific standards; delivery consistency checks pages, controls, navigation, declared
   outcomes, shared styles and current dependency fingerprints. Omissions, unauthorized additions, conflicts
   or unresolved inconsistency are FAIL. Check only current scope and state exceptions/unverified behavior.
   This requires neither rendering nor a browser and creates no independent prototype QA.
8. Confirm that every concrete changed page can be handed to the user through its direct absolute
   HTML path, and that the handoff names the changed scope and declared operation sequence. Static
   validation proves file readiness; it does not claim that an Agent rendered or operated the page.
9. Record `baseline_ready`, `ia_ready`, `prototype_verified`, and `visual_review_ready` only as
   automatic workflow evidence. Only the PM may record `visual_approved`, and approval remains in
   workflow task state. PM preserves recoverable approval evidence in the existing saved plan when
   the task-level policy saves one; this verifier creates no plan or companion approval document.

## On-demand feedback review

For managed delivery on Codex and Claude Code and on-demand review of feedback already provided, follow the [feedback consumption contract](../xy-ui-design/references/prototype-feedback.md). When resolving with `source_pack.py resource` or paging with `helper` and `lib/documents/context_read.py`, use `platforms/shared/skills/xy-ui-design/references/prototype-feedback.md`. Follow step 5 for host-specific delivery, consulting that contract as needed for annotations, source verification and historical formats. Apply reviewed feedback only within current authority. Return current static evidence after revision and retain existing requirements and applicable visual approvals.

Real browser integration checks for the production `templates/prototype` tools verify the template product itself. They grant no default browser operation on business prototypes and do not change the boundaries below.

## Prototype browser boundary

Prototype verification MUST NOT invoke Computer Use or browser automation by default. Do not open
or operate prototype pages through Computer Use, Playwright, `/browser`, a browser MCP, or an
equivalent UI-driving tool merely to reach `prototype_verified` or `visual_review_ready`.

Only either of these user-originated conditions permits the smallest scoped prototype-browser
operation:

1. the user explicitly requests automated operation or browser testing of the prototype; or
2. the user reports that the prototype cannot open or that a concrete interaction is broken, and
   browser operation is needed to diagnose that reported failure.

Prototype complexity, interaction count, material UI risk, host capability, PM preference, or
missing browser evidence does not create an exception. An allowed diagnostic operation is not a
default gate, does not replace user visual approval, and must not create persisted browser evidence.

## Verification ownership and PM review

The `xy-uiux` task owns the deterministic static prototype-verification coverage defined above and
returns current, internally consistent evidence. Record requirements-coverage, standards-conformance and
delivery-consistency self-checks in existing `static_checks` below, issues in `blocking_findings`, and the
conclusion in `result`; add no report or approval. The user still gives final confirmation of concrete pages,
and functional QA after production implementation remains. A host without browser capability is fully capable
of completing the default procedure; browser evidence is not required and the PM must not supplement
it merely because the host could not render or operate the prototype.

Before user handoff, the PM independently compares the concrete page behavior, developer notes and linked requirements with the frozen
approved requirements, applicable solution decisions and acceptance criteria. The PM rejects omitted, invented, broadened, or
conflicting behavior and returns it to `xy-uiux`; it must not ask the user to approve a knowingly
divergent contract. When a page declares a path in `data-prototype-plan-source`, the PM checks it against the actual approved
requirements Markdown for this request. The approved requirements govern the design association even for pages with no declaration.
The PM also reviews scope, contract completeness, static evidence freshness and
consistency, fingerprints, and the user-approval handoff. This is a text-and-requirements conformance
review, not browser testing. The PM does not repeat completed static verification. Missing, stale, or
contradictory evidence or a fingerprint mismatch triggers only the smallest affected static recheck;
it does not authorize Computer Use or create a second verification pass.

Integrated QA consumes this frozen handoff instead of activating this procedure again. QA may run
deterministic workspace validation and dependency-fingerprint recomputation, whose machine process
reads complete dependency bytes, but QA does not open or automate the prototype and does not preload
the complete prototype source tree. Missing or stale handoff evidence returns to the PM for
`xy-uiux` rework. This restriction applies to the prototype artifact, not to risk-based testing of
the real production implementation.

## User handoff boundary

The PM MUST provide a direct link to each concrete changed page.

Antigravity supplies the absolute path or file URI of each concrete HTML page that passed static verification. On Codex and Claude Code, supply the prepared concrete file URIs and matching independent review entry verified by the PM. A root index or unfinished template cannot substitute for the design page.

The visual-confirmation workflow MUST NOT generate, persist, attach, or present screenshots.
Do not create image assets unless the user explicitly requests an image asset; an image never
substitutes for the interactive page.

Do not create companion design, mapping, QA, or baseline Markdown; a Manifest; a screenshot
directory; or any other companion metadata. Update stable pages in place.

## Report

Return only concise task evidence:

```yaml
prototype_verify:
  result: PASS | FAIL
  prototype_refs:
    - path: <docs.standards_root>/prototype/<stable-page>.html
      clickable_absolute_path: <absolute-html-path>
      localhost_url: null
      dependency_fingerprint: <verified-value>
      changed_scope: []
      declared_operation_sequence: []
  validator:
    command: <exact-command>
    exit_code: <integer>
  static_checks: [] # Use this list for requirements coverage, standards conformance and delivery consistency, with evidence and limits for each.
  blocking_findings: []
  pending_business_gate: none | visual_approved
```

At delivery, `clickable_absolute_path` points to concrete HTML. Antigravity delivers that page directly and sets `localhost_url` to null. On Codex and Claude Code, deliver the page after prepare-delivery with open’s file URI delivery_url in the response. Use only a separate secret-free review bootstrap URL for `localhost_url` on managed delivery. A missing review blocks the PM handoff. The physical HTML is the authoritative original and complete delivery entry. The file neither starts/discovers a service nor holds a control token.
