# Unified HTML Prototype Canvas Format (Only `prototype` Mode)

Use only within the currently authorized prototype-design scope, carrying forward the existing
`xy-uiux` canvas contract. Final delivery remains high-fidelity interactive HTML; early wireframes
serve only IA. The presentation canvas does not replace product design, create prototypes for other
branches, or add confirmation.

- The deliverable remains a directly openable HTML prototype with demonstrable interactions. Figma
  is only an analogy for the canvas presentation; do not switch delivery to a design tool or require
  an editor, draggable artboards, or toolbars.
- Each product page has one independent, stable HTML file; update existing pages in their original
  files and add files only for new pages. Output separately the different platform pages that need
  design; do not combine multiple product pages in one HTML or force presentation of all three
  platforms. Demonstrate a page's dialogs, loading, empty, error, and success states interactively in
  that HTML without separate state pages. Antigravity checks the original and dependencies under the [static verification contract](../../xy-prototype-verify/SKILL.md) and directly delivers the concrete page’s absolute path or file URI. In Codex and Claude Code sessions the designer changes only assigned HTML and any explicitly authorized missing base CSS. For a shared binding use the [shared Writer protocol](../../xy-workflow/references/dispatch.md#shared-writer-changes). Edit only assigned originals after binding. Preserve managed tags on existing pages. The PM runs [session preparation](../../xy-workflow/references/closeout.md#prototype-visual-acceptance) on the verified originals. This runs `prepare-delivery --root --adapter --pages` idempotently and then `open` with explicit project, adapter, requirements, request-id and concrete pages before freezing evidence. If preparation is missing, open reports preparation_required without modifying business HTML. It returns concrete HTML file URIs in `delivery_url` and `delivery_urls` with the full shared zoomable canvas and initially collapsed directory. An unprepared bare template is incomplete.
  “进入评审” opens the current page’s exact `review_url` in a new tab with `noopener`. Review starts in annotation mode without a directory, persistent browse mode or developer notes. Both views read the same physical original and reuse canvas components while keeping separate camera and interaction state.
  Do not generate a new navigation index or copy generic tools into new projects. Do not delete an existing business homepage or unknown file by name. Historical `prepare` and feedback 2/3/4 bundles retain their own index, assets and consumption semantics.
- For a bounded revision to a historical page, preserve the original compatible
  structure, shared styles and interaction contract, including the supported
  historical English contract summary. The new-page template requirements do
  not require converting such a page as part of an unrelated edit. If the
  selected adapter has no existing standards or project index, apply the
  applicable built-in rules. Read all existing authorized project sources.
  Use the bound static validator to identify actual structural errors.
- Before creating a concrete page as a bound Writer, use the verified `prototype_templates`
  locate result from the current binding. Independently check the host, physical plugin root,
  version and both file digests against that package. If Bash is limited to approved
  verification commands, compare the binding with a fresh PM `prototype-templates locate`
  result and use native Read to compare both complete files with their package originals.
  Record who computed the digests. Stop on mismatch or a missing pair.
  Never obtain PM session data. Outside this binding use the fixed read-only entry in the current host’s verified physical plugin.

  ```text
  bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" prototype-templates locate
  ```

  Read the returned `assets` only on `status: ready`. Start the page from its `page.html`. The matching `prototype.css` supplies the base styles. Prefer a compatible `prototype.css` already in the project. Use the returned CSS for a necessary new local base style only when that path already has write authority, preserving project-relative links. Consume both templates from the same locate result, checking physical plugin source, version and both digests. For `not_provisioned`, ask the PM to prepare through the same source and retry. Return the specific error for a nonzero exit. Keep the bare template independently openable and prepare appropriate tools for the delivery branch. On Codex and Claude Code, prepare-delivery inserts the fixed relative entry tag before the first business script and prepares the managed `.xy-prototype-entry` link and exact ignore entries. Generic resources stay in the central tools without persisting a second copy of business HTML. Create only authorized page/business-style paths. Preserve the
  unified page header, `.prototype-stage`, `.prototype-frame`, product slot
  `data-prototype-page-content`, and bottom page contract. Fill in page information and explanations
  and set `data-prototype-platform` and `data-prototype-display`; Web defaults to `responsive`, while
  iOS/PC uses `fixed` with `--prototype-frame-width` and `--prototype-frame-height`. Replace placeholder
  content and complete the contract; template explanations are not project facts.
  In a managed prototype task, a newly authorized `prototype.css` must match the bound
  template byte for byte, including its final newline. Keep page-specific styles in an
  inline `<style>` in the authorized HTML. If existing shared
  CSS lacks shell styles, request separate maintenance outside the session prototype task. Add only missing `--prototype-*` presentation tokens and supporting shell
  rules from the located template CSS after confirming explicit write authority; do not overwrite
  product styles with an entire file. Without write authority, return to the PM to adjust current
  scope. Top-of-page layout explanations, actual display mode/dimensions, and contract records must agree.
- Arrange each concrete HTML vertically: current page name and compact summary
  → high-fidelity product view → requirements Markdown, optional historical HTML, platform/dimensions,
  and necessary demo explanations → developer notes collapsed by default. The single
  nav.prototype-requirement-links requires one link to the primary Markdown and allows one HTML link only
  when the corresponding historical file exists; the body's data-prototype-plan-source binds the
  canonical Markdown under the configured plans directory. Additional Markdown links must be cited
  directly by that plan. Notes may cite other Markdown within the plans directory. The primary plan
  alone anchors review. Every navigation link opens independently
  with target="_blank" and rel containing noopener. Plan Markdown-to-HTML generation is retired.
  When the page chiefly illustrates an existing rule, its requirements link may point to the actual section or explicit anchor in the Markdown. For multiple rules on one page, link their common section. If design comes first, wait for the PM to confirm the original’s location before linking. Use real business copy in the UI. Put requirement IDs, development constraints and verification notes in the page’s delivery information.
  Leave unbound templates empty without fabricated links. The iOS/PC product area is a horizontally
  centered fixed artboard; the Web product area defaults to a naturally expanding responsive webpage.
  The contract area stays outside the product area and is collapsible by default; it does not consume
  product-interface space or remain fixed over the bottom of the browser.
- Use a simple, neutral outer presentation canvas; its background, dimension labels, presentation
  navigation, and contract area are not part of the product interface. Do not require wallpaper or
  generate background images. The artboard contains only the current page's product interface and
  its interactions.
- Keep the original page title, description, requirements navigation and developer notes outside the product slot. On Codex and Claude Code the concrete `file://` HTML is the complete delivery entry. Its directory uses the project’s public catalog and selects the current page by actual filename. Do not overwrite other requests’ pages with a single active_request. Project the single delivery.html shell into the central classic script without manually duplicating tools or business HTML in the project. The top-level file assembles one shell before business execution. One separate design iframe runs the business page once. Only that file branch allows allow-scripts allow-same-origin to support relative assets. HTTP review allows only allow-scripts. The public binding contains no token and serves only the same-page review bootstrap with noopener. The file opens no control connection and obtains no token. On invalid preparation or binding, give accurate recovery instructions to rerun explicit prepare-delivery/open. Do not guess ports, cold-start or falsely report readiness. Keep machine paths, ports, credentials and dynamic review_id out of originals. Parent/child must verify the exact window, page, nonce and null origin. The HTTP bootstrap independently verifies top-level navigation and supplies its secret only in the response. Product navigation, scrolling and overlays stay in the product area. In review, the indicated modifier enables temporary interaction and release resumes annotation. Real dialog/popover elements must remain selectable and annotatable in the parent canvas. In the full file delivery shell, directory and camera tools float over the canvas without displacing the product or showing the old large-heading backdrop. Original developer notes remain viewable in a large delivery-shell dialog. The shell need not repeat the original page’s full explanatory sequence below. See the feedback contract.
- First determine platform and layout scope from the current task and project design standards.
  For fixed previews, reuse existing baseline dimensions first; if no baseline exists, choose and
  explicitly explain one. Responsive Web needs no invented fixed dimensions. Keep previews consistent
  within the same platform and design scope; use logical dimensions (CSS px), not device physical pixels.
- iOS: Use a fixed-width, fixed-height artboard for the selected iPhone, reflecting its safe areas,
  status bar, and bottom gesture area.
- PC clients: Use the project's selected fixed baseline window dimensions, presenting the title bar
  and window controls according to the actual product and target platform. macOS may show red/yellow/
  green buttons; do not apply that appearance to Windows or frameless clients.
- Web: Default to `responsive`; `.prototype-frame` is only a content container without window
  decoration. Do not fix its width/height, add device borders, or force internal scrolling. Lay out
  content according to available width and project responsive rules, allowing ordinary media queries;
  the product's own maximum content width and navigation still follow project standards, and the three
  presentation areas remain independent. Use `fixed` only when fixed-viewport comparison is explicitly
  required, and record baseline dimensions.
- In `fixed` mode, the outer browser is only a presentation canvas and cannot alter the artboard's
  internal baseline layout. Layout breakpoints follow artboard container queries; appearance/
  accessibility media queries may remain. When space is insufficient, allow canvas scrolling or
  proportional scaling without stretching, changing aspect ratio, or clipping necessary actions.
  Long product content scrolls in designated areas inside the artboard; top bars, bottom bars, and
  in-page overlays use the artboard as their layout boundary instead of the entire browser window.
- Keep platform and artboard dimensions in existing page presentation metadata. In the original’s “开发说明”, the UI Agent records only confirmed behavior that developers cannot infer by interaction. Link existing rules to their source requirement section and omit restatements of ordinary navigation or visible states. Empty notes are valid. Return unresolved rules to the PM.
  For confirmed directory groups, set `data-prototype-group="platform/module"` on the body. For legacy Codex and Claude Code pages, use `prepare-delivery --group "platform/module" --pages …` with the verified list. Preserve existing groups, keep pages without grouping evidence accessible and add no Manifest.
- Fixed dimensions constrain only the prototype preview, not the actual product's multi-device
  adaptation, Web responsiveness, or client-window resizing. Add no confirmation stages, automated
  browser operations, or QA process. Apply only to the currently authorized prototype task without
  automatically reworking all existing prototypes; this creates no prototype tasks for
  `standards_only` or user-selected direct-development branches.

- For node feedback, read the [feedback revision contract](prototype-feedback.md) as needed. Delivery tools live in the central shell assembled by the concrete file HTML. Independent review opens directly in annotation mode. User change proposals confer no product DOM, approved baseline or task approval. Revise stable HTML in place and deliver under original static acceptance and applicable visual confirmation. Add no spec, sidecar or independent design report.
