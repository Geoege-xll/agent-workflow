# Writing and reviewing a plan

Use this guidance when drafting or materially revising a plan, when the PM checks it before saving or handing it off, and when the single QA reviewer examines it. Start with the current requirements, approvals, source and necessary evidence. Do not repeat the interview or preload unrelated plans. `xy-plan` returns a draft. The PM alone writes the plan file, and read-only QA returns findings to the PM. Keep Light documentation proportionate to actual save and recovery needs. This reference does not trigger Full, a DAG or independent QA.

## Organize the plan around established facts

Write for the user, implementers, QA and whoever resumes the work. They should be able to find the current scope, the basis for decisions and the next step. Distinguish approved requirements, open proposals, the last accepted baseline and work awaiting acceptance. Check whether existing material explains the goal, constraints, interfaces, acceptance and necessary tradeoffs. Fill actual gaps. Check facts available in source or existing evidence first. Use the existing clarification and approval path for choices affecting scope, behavior or authorization. Do not present guesses as confirmed requirements or add a writing questionnaire or per-section approval.

Give each enduring fact one topic. Describe the behavior readers can currently observe, its scope and exceptions, then the approved changes for this iteration and their observable acceptance criteria. Full keeps five metadata items and a substantive `## 需求与验收`. Use other sections as needed. An acceptance claim must identify the delivered behavior, version and original evidence. See [writing a stable topic](../../xy-workflow/references/plan-lifecycle.md#write-a-stable-topic) for fields and compatibility.

## Revise only what changed

Address sections with missing facts or tradeoffs first, then check that the goal and acceptance criteria summarize the current solution accurately. Edit the affected passages in place. Avoid reprinting the document, appending contradictory patches or accumulating a completion entry for each round. For a change in how people use a feature, describe a real scenario: who acts, under what conditions and what they see. If failure changes their next step, explain what survives, whether they can retry and where to resume. Another reader should be able to judge the outcome themselves. An ordinary spacing fix can use the confirmed style and existing verification entry point.

Choose detail according to the reader's decision. For consumers, explain their goal and what gets in the way. For multi-party workflows, identify who has permission and who receives the handoff. For work performed by an Agent, identify who authorizes it and when a person takes over. Include only roles and conditions affecting the feature. Start with the current conclusion and its scope. For a pending user choice, give the recommendation, impact and decision owner. Update the same passage once decided. Define measurement start and end points, conditions and counting rules only when metrics affect acceptance.

Use stable requirement IDs to connect states. After prototype delivery, link the requirement to the state on the concrete HTML page and link the page's requirement navigation back to the rule section in the same topic. When design comes first, retain the delivered pages and open questions. Add the link once the rule exists. After acceptance, record delivered behavior with actual results and evidence. Keep only necessary conclusions and sources in the document. Leave long output, tool logs and implementation details at their original locations.
Give each fact one authoritative passage. Use clickable relative paths for project documents and link sections to actual headings or explicit anchors. When the architecture document already explains the code structure, keep only the capability-specific tradeoff and a link in the business topic. Remove repeated explanations that do not affect decisions or recovery.
Explain abbreviations, states and key assumptions. Mark unverified claims. Describe specific results rather than vague promises to handle edge cases or add tests.
Before saving a topic, [locate the existing topic](../../xy-workflow/references/plan-lifecycle.md#locate-an-existing-topic) and edit the original. If it retains historical requirements and will support the current prototype review, [mark the current requirements](requirements-markdown.md#current-source-and-prototype-coverage). Keep necessary history and references readable in place.

The single current Harness handoff may group facts under “已验证／待验证／剩余工作／阻塞与下一步”. Keep only stable topic facts and essential references in a plan. An existing recovery entry may point to that request. Do not copy attempts, logs or outstanding task lists into a topic.

The phase describes the current iteration. The accepted version and “验收结果与当前已交付行为” describe the baseline readers can still rely on. An iteration in progress may retain an existing accepted version. When shortening a plan, preserve the actual approved scope, prototype pages and states, necessary fingerprints, acceptance sources and still-valid tradeoffs. Before replacing stale material, verify that unique historical information and full evidence are recoverable at their existing locations or from actual Git history, and repair references. Git cannot restore uncommitted or untracked material. If recoverability is uncertain, retain the material and mark its historical scope.

<a id="在现有自查与唯一-qa-中检查读者理解"></a>

## Check what a reader can establish

The PM's self-check and the existing single QA reviewer should answer these questions from the plan and its necessary evidence links, without asking the author to explain:

- What problem does this iteration solve? What is in scope, and what is excluded?
- Which requirements and acceptance criteria are in force? Which are open?
- Which version and behavior were accepted previously, and how does the current goal differ?
- Which results have been verified? What still needs verification or completion? What blocks progress, and what can safely happen next?
- Which recoverable evidence supports approval and which supports acceptance? Can a reader locate the applicable scope and necessary prototype links?

Check that each section serves its heading, that the phase agrees with the delivery description, and that assumptions are explained. Look for duplication and contradictions. If an answer is unclear, locate the misleading or missing passage or link. The PM corrects it in place. Reopen clarification or approval only for a material scope change. Formatting and wording fixes require no new business confirmation. QA uses the same round and handoff. Do not create a reader Agent, report, gate or second reviewer. A format check establishes only that the selected document follows its protocol. A reader check identifies comprehension gaps. Neither grants approval, QA PASS or delivery status. Follow the plan lifecycle for when to save and verify the specified file. Do not rerun checks after every tool write.

## Sources and how this project uses them

- Use real roles and scenarios to connect behavior, failure recovery and observable acceptance. Link the existing topic and concrete HTML prototype in both directions when needed. [Open VibeCoding PRD guidance](https://github.com/mileson/open-vibecoding/blob/0468ec937386e0fdccb093c8a81bf50f63fb4a57/skills/open-vibecoding-prd/SKILL.md) · [Choosing content for the reader](https://github.com/mileson/open-vibecoding/blob/0468ec937386e0fdccb093c8a81bf50f63fb4a57/skills/open-vibecoding-product-document/SKILL.md)

- Maintain topic pages in place, connect them with explicit links, retain original sources separately and use an index for discovery. This project reuses PROJECT, STANDARDS, topics and existing evidence locations. [Karpathy's original LLM Wiki gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- Describe current behavior separately from the proposed change. After acceptance, update only the facts that changed. [OpenSpec specifications and changes](https://github.com/Fission-AI/OpenSpec/blob/main/docs/concepts.md)
- Use reader questions in the existing PM self-check and single QA review to test scope, evidence and next steps. Edit only the passages with gaps. [Pinned Anthropic doc-coauthoring guidance](https://github.com/anthropics/skills/blob/00756142ab04c82a447693cf373c4e0c554d1005/skills/doc-coauthoring/SKILL.md)
- Use descriptive link text and explain in context which rule, interaction or decision the reader needs. [Google developer guide to cross-references](https://developers.google.com/style/cross-references)
