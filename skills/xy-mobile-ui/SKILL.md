---
name: xy-mobile-ui
description: "Guide design, implementation, and review of native iOS, iPadOS, Android, and WeChat Mini Program interfaces, including safe areas, keyboards, navigation, state lifecycle, and accessibility."
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


# Mobile UI guidance

Identify the target platform and navigation model first. Check keyboard, safe areas and back navigation against that platform. For a mini program, use its own runtime and navigation constraints.

Designers, implementers and QA select this Skill within their roles when a task affects relevant behavior in native iOS, iPadOS or Android UI, or a WeChat Mini Program. Ordinary Web (including mobile H5), desktop, pure business logic and unrelated copy generally do not need it. For H5 embedded in a native app or Mini Program, apply this guidance only to affected host interactions. Use existing Web guidance for the page itself.

Use relative links to navigate the discovered Skill. When resolving with `source_pack.py resource` or paging with `helper` and `lib/documents/context_read.py`, use canonical paths in the verified package, such as
`platforms/shared/skills/xy-mobile-ui/references/mobile-rules.md`.

1. Read the [shared mobile rules](references/mobile-rules.md) in full. Select applicable clauses for current requirements, project standards and the actual page.
2. Read the affected platform references for [Apple](references/apple.md), [Android](references/android.md) or [WeChat Mini Programs](references/wechat-miniprogram.md). Use the actual framework, integrated component library and supported OS or base-library versions. For an actual SwiftUI platform knowledge gap, select verified local official resources through `xy-apple-guidance` as needed.
3. Design uses the existing page contract. Development and QA use the existing handoff. Read [sources and licenses](references/sources.md) only for source verification or maintenance.

Apply existing design and engineering standards and approved project scope. Use the existing stack, dependencies and system baseline and the authorized prototype, confirmation and independent QA processes.
