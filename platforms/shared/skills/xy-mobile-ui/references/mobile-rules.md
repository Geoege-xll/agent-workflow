# Shared mobile UI rules

Apply these clauses to native iOS, iPadOS and Android interfaces and WeChat Mini Programs as relevant to the current task, approved requirements and project standards. Use rule IDs to locate clauses at handoff. Interpret behavior through the actual container and platform capabilities. Consult the matching platform reference for implementation.

## Record behavior in the existing page contract

Keep [in-page developer notes](../../xy-ui-design/references/prototype-canvas.md) in authorized HTML. Add only confirmed rules that a developer still cannot determine after interacting with the prototype. Link existing rules to their original requirements section. Notes may stay empty when nothing is needed. Return undecided behavior to the PM. Reuse existing display metadata for platform and artboard information.

Implement interactions the HTML can demonstrate in the same workspace. For system bars, keyboard types, gestures, lifecycle and accessibility services, HTML can simulate states and expected outcomes. In the existing build-verification handoff, implementers supply platform runtime evidence with the environment and observed result, distinguishing simulators/emulators from physical devices. QA checks the page contract, production code and existing evidence for affected behavior. Use settings and devices that can resolve the question and record any behavior lacking runtime evidence.

## Safe areas and keyboard `mobile-insets-001`

- **Applies when** the page extends to system edges, scrolls, has tabs, fixed actions or text input, or a parent and child both manage occlusion.
- **Developer notes** may describe confirmed fallback and occlusion ownership for narrow windows or floating keyboards if the page cannot show them clearly.
- **Implementation** assigns one layout layer to convert native safe-area or keyboard insets to space for the same edge and obstruction on the same layout chain. Retain space already handled by the parent. Children consume only the remainder or their actual component height. Backgrounds may extend. When a bottom bar occupies the scroll viewport, let the container provide room automatically or reserve the bar height once in the scroll area. Coordinate input focus and scrolling so the active field, last item and primary action are reachable. If the keyboard obscures too much, use the contracted scroll area or an explicit dismissal path.
- **Evidence** identifies the responsible layer and parent/child propagation. In the native runtime, scroll to the last item, change focus and open and close the keyboard with representative system-bar and input-method settings. Verify there is no double spacing or content hidden behind bars and the primary action works. Include landscape, split view or a floating keyboard only when they affect this page.

## Navigation and Back `mobile-navigation-001`

- **Applies when** changing a navigation stack, top-level tabs, detail entry, dismissible overlay or exit from editing.
- **Developer notes** may describe confirmed system Back priority and triggers for keyboard, overlays or unsaved input when interaction cannot reveal them.
- **Implementation** reuses the real routing stack and system components. Intercept Back only in the corresponding state and process one layer per action. Preview and cancellation of interactive Back retain the original route and data. Navigate only on commit. Preserve or reset each top-level entry’s state and stack according to approved behavior.
- **Evidence** exercises detail round trips, tab round trips or overlay dismissal via native buttons and supported system Back methods. For interactive gestures, cancel once and commit once, checking route, selection and edited content. Cover entry points affected by the change.

## State lifecycle `mobile-state-001`

- **Applies when** pages read async data or shared state, submit, filter, restore scroll, reenter or respond to configuration changes.
- **Developer notes** may describe confirmed input retention and retry conditions after configuration changes, process recreation or unknown submission outcomes when interaction cannot show them.
- **Implementation** obtains renderable state from the architecture’s actual owner. Bind subscriptions and resources to the page lifecycle. Trigger one-time actions at the intended interaction or lifecycle event. Restore state at the appropriate scope and retain it for the required duration. Check duplicate submission and async completion after navigation so a departed page cannot handle late results or replay actions on redisplay.
- **Evidence** checks the state owner, subscription start/stop points and restoration boundary. Exercise affected first entry, return, background/foreground or recreation and observe loading, restoration, errors and retries under the contract. Check for duplicate submission and stale result overwrites.

## Accessibility `mobile-accessibility-001`

- **Applies when** adding or changing controls, labels, status feedback, text layout, focus or custom animation.
- **Developer notes** may record confirmed special screen-reader actions, focus restoration or reduced-motion alternatives that cannot be inferred from the page.
- **Implementation** preserves native accessibility semantics where possible. Check actual hit regions and conflicts between neighbors using platform-specific size guidance. Adapt text and layout to system font settings. Give errors, selections and results distinguishable text or semantics. Match focus order to visible order. For custom displacement, scaling or repeated animations affected by system settings, provide static or low-motion forms with the same outcome.
- **Evidence** checks copy and primary actions at applicable larger font sizes and independent activation of adjacent targets. Use VoiceOver or TalkBack to check names, roles, states and focus, including focus after closing overlays. When motion changes, verify results and feedback with reduced motion enabled and disabled.

## Using developer notes in implementation

Use the following scenarios only for confirmed behavior that implementers cannot determine by operating the prototype. Link directly to an existing requirements section in page navigation when it supplies the complete rule.

### Form with a fixed submit bar

The form already demonstrates input, scrolling, submission and validation. A developer note could add “明确失败后保留输入并允许重试；超时导致结果未知时先查询原提交结果”. On the target runtime, the developer verifies last-field and submit reachability when the keyboard opens/closes, and checks modal behavior, system Back and screen-reader focus under existing requirements. For custom WeChat navigation, also check menu capsule clearance and how the input control and page layout share keyboard responsibilities.

### List with bottom navigation

The list already supports detail entry, return and tab switching. Developer notes can specify a restoration rule, for example returning to the top if the original scroll anchor was removed. On the target platform, verify system insets, the last item and focus, interactive Back cancellation/completion and the confirmed restoration conditions.
