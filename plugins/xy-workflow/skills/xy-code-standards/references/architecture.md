# Architecture and incremental evolution

Consult the relevant sections when separating responsibilities, reusing behavior across modules, assigning state ownership or evolving a public contract. The applicable [engineering rules](rules.md) govern general constraints.

## Trace responsibilities from a real entry point

Trace an existing page, command, route or task to its outcome. Identify the code that interprets business rules, maps protocols, writes state and handles failure. Use callers, build dependencies and existing verification to distinguish pieces that change for the same reason from ones forced to change together despite independent needs. `eng-common-010`, `eng-common-011`, `eng-common-012`

| Observation | Boundary to try first |
| --- | --- |
| Private pieces serve one business responsibility, share a lifecycle and always change together | Keep them together in the same file. Extract private functions, types or components as needed |
| Responsibilities can change independently, such as protocol parsing and eligibility decisions in one entry point | Separate rules and mapping within the existing module. Let the entry point coordinate the actual flow |
| Different callers agree on inputs, results, errors and ownership of a capability | Reuse or extend an existing entry point. If none fits, extract it into the capability owner |
| Cross-module access needs limits, or separate builds or deployment are necessary, and existing boundaries cannot express that | Weigh the constraints of a new module against build, migration and maintenance costs before selecting a project-supported boundary |

CLI argument parsing and help text can live in one file. If a background job also uses import validation, put shared validation in the import module and let the CLI and job handle their own output. If missing fields mean different things to the two callers, clarify the contracts first. Sharing one validator with a `forCli` option can leave each caller guessing about defaults.

## Inspect dependencies and public contracts

Inspect actual imports, build dependencies, public signatures and composition entry points. Source dependencies between modules should point toward the public contract that provides the capability. Keep concrete pages, storage implementations and framework internals out of that contract. Runtime call order can differ from source dependency direction. `eng-common-008`, `eng-common-010`, `eng-common-013`, `eng-common-014`

When business rules must be decoupled from a frequently changing external protocol, define a small contract for the operations the business needs. Let adapters implement it and the existing startup or composition entry point select the implementation. For example, the import flow only needs to save validated data under its contract. The storage adapter maps and executes the operation. Reuse existing storage entry points when their semantics fit. If two modules start importing each other, identify the owner of the data or behavior and see whether they can collaborate through its contract in one direction.

When extending an open-source foundation or external framework, prefer existing public APIs, extension points or adapters. For necessary upstream edits, confirm writable scope under `eng-common-029`, minimize the patch and verify existing downstream behavior and the affected upgrade path. Apply `eng-upstream-001` and `eng-upstream-002` to protected paths.

Verify public interfaces under `eng-common-009` in the [general engineering rules](rules.md#configuration-errors-and-maintenance). Prefer an accessible real call site authorized for verification. If a new or existing entry point has no such caller, invoke the actual public entry with representative known contract inputs. Check outputs, errors and applicable behavior and identify real consumers still unverified at handoff. Can callers infer required inputs, results, failure meanings, applicable cancellation and side effects from parameters, return types and project conventions? If each caller must unpack responses, interpret driver exceptions or remember a hidden call order, check whether the owning boundary can eliminate that duplication.

## Trace state and side effects

Identify the authoritative state source, permitted update entry points and the system that actually performs writes. A view can own its filter criteria and derive results from those criteria and the original list. The business contract designates the authority that confirms persisted business outcomes. If both a view and a background job submit changes, check that both use the same business decision entry point. `eng-common-025`, `eng-common-026`

Trace where reads, external calls, commits and publication occur. Identify who may decide to perform each side effect and who owns and releases each resource. For applicable transaction, cancellation, retry, concurrency and recovery semantics, see `eng-common-017`, `eng-common-026`, `eng-common-027` and the relevant [boundary reasoning](boundary-reasoning.md) sections.

For tradeoffs between patterns, select [design pattern examples](design-patterns.md) that address the actual variation.

## Evolve through compatible steps

1. Trace actual producers to affected consumers and inspect public interfaces, existing data and deployment boundaries. Field meanings, defaults, error types, configuration and read/write ordering between versions can affect existing calls. Before migration, determine what behavior must be preserved and which consumers cannot update together. `eng-common-014`, `eng-common-028`
2. Make the smallest usable change at the existing boundary. For staged transitions, first establish a compatible entry point that preserves existing behavior, then migrate actual callers. Determine which old paths still need support and for how long. For a persisted field rename across concurrent versions, check read/write compatibility and historical data before switching consumers. Define recovery at each step, especially whether a rolled-back version can read data already written. Bring out-of-scope contract breaks, affected callers and migration risks to the PM under the existing process.
3. Select entry points under `eng-common-009`. Check results and relevant failure, cancellation or recovery. Include historical data, independently deployed consumers or real composition when necessary. Focused tests can isolate rules. Real entry points and dependencies verify wiring and cross-boundary behavior. In the existing plan and QA handoff, identify affected consumers, compatibility strategy, results and evidence gaps. Select scope under `eng-common-019` and `eng-verification-001` through `eng-verification-003`.

## Choose implementation from facts

- Follow actual call chains to establish the behavioral goal, entry points, data/state owners and consumers.
  Use nearby code, tests and executable configuration to distinguish facts, assumptions and gaps. Verify
  discoverable facts first; return unresolved tradeoffs affecting contracts, permissions or side effects to
  the original decision-maker. Do not automatically treat an observed old implementation as an upgrade target.
- Before reuse, check semantics, inputs/outputs, failure modes and dependency direction. Before extraction,
  identify the actual shared responsibility, variation point or isolation benefit. Similar syntax, fewer lines
  or anticipated future extension does not justify consolidation or added layers.
- Compare approaches by their changed behavior, preserved contracts and affected consumers; choose the smallest
  complete change that meets current requirements. Remove redundancy caused by this change and report other
  issues within the original task boundary. Explain non-obvious tradeoffs with comments required by applicable
  standards and update those comments with behavior.
