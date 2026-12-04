# Sources and adoption boundaries

Read this file on demand for maintenance and traceability. It is not required for every implementation and does
not require network access or installation/execution of third-party tools. Only methods are borrowed below;
the text was originally reorganized in Chinese. Project standards, authorization and verification contracts retain authority.

## Karpathy community guidelines

- Original entry: [forrestchang/andrej-karpathy-skills](https://github.com/forrestchang/andrej-karpathy-skills);
  it redirected to `multica-ai/andrej-karpathy-skills` when checked.
- Primary file: [karpathy-guidelines/SKILL.md](https://github.com/multica-ai/andrej-karpathy-skills/blob/main/skills/karpathy-guidelines/SKILL.md).
  Its frontmatter declares `license: MIT`. This community project organizes Karpathy's observations;
  do not describe it as his official release.
- Adopted: distinguish assumptions explicitly, control change scope and judge completion by verifiable results.
- Not adopted: fixed line-count targets, a blanket ban on abstractions used once, stopping to ask about every
  question, or the examples' test-first steps. Judge abstraction, confirmation and new tests by actual boundaries
  and existing contracts.

## Vercel official engineering Skill

- Primary repository: [vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills).
- Primary file: [react-best-practices/SKILL.md](https://github.com/vercel-labs/agent-skills/blob/main/skills/react-best-practices/SKILL.md).
  The file credits `vercel` and declares `license: MIT`.
- Adopted: organize concerns by actual impact and use matching conditions to determine detailed reference reads.
- Not adopted: React/Next.js APIs, caching/rendering rules, dependencies, versions or that stack's risk ordering;
  do not generalize them into requirements for every language/project.

## General architecture decisions

- Microsoft Learn uses separation of concerns, explicit dependencies and dependency inversion to assess coupling between business rules and infrastructure. Introduce interfaces or modules only for actual project benefits. The examples target ASP.NET Core. [Architectural principles](https://learn.microsoft.com/en-us/dotnet/architecture/modern-web-apps-azure/architectural-principles)
- The official Go guide describes layouts for packages, commands and servers. A basic package can start as one source file. The principle of defining public boundaries from real consumers transfers to other projects. The directory layout and `internal` import restrictions apply to Go modules. [Organizing a Go module](https://go.dev/doc/modules/layout)
- The React tutorial identifies components from the UI and data, minimizes mutable state and assigns owners. Its state ownership and derivation approach can transfer. Its component tree, props and state APIs belong to React. [Thinking in React](https://react.dev/learn/thinking-in-react)

<a id="设计模式案例"></a>

## Design pattern examples

- Addison-Wesley’s publication page lists the GoF book’s scope and chapters as terminology background. The project independently selected and wrote twelve examples from everyday engineering scenarios. [Design Patterns publication and contents](https://www.informit.com/store/design-patterns-elements-of-reusable-object-oriented-9780321700698)
- Microsoft Learn’s anti-corruption layer isolates semantic differences between systems. The import example adopts protocol and error mapping at a boundary. Deployment topology follows the project’s needs. [Anti-Corruption Layer pattern](https://learn.microsoft.com/en-us/azure/architecture/patterns/anti-corruption-layer)
- Oracle’s Java `Comparator` documentation shows sorting with different functions that share one comparison contract. The strategy example adopts that form of substitution. Actual types and defaults follow project conventions. [Comparator](https://docs.oracle.com/en/java/javase/26/docs/api/java.base/java/util/Comparator.html)
- W3C SCXML describes execution through states, events and transitions. The job example uses those concepts with existing language features. AWS explains request identifiers for idempotent retries when the outcome is unknown. Retry and outcome verification follow the project contract. [SCXML](https://www.w3.org/TR/scxml/) · [Making retries safe with idempotent APIs](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/)
- Android documents constructor injection, factories and `AppContainer` scope management. The export example separates instance creation from dependency composition. The project chooses its composition entry point and tools. [Manual dependency injection](https://developer.android.com/training/dependency-injection/manual)
- Oracle’s Java `FilterInputStream` wraps streams and forwards reads and closes. The decorator example extends an existing contract. Ownership and close semantics follow the project. [FilterInputStream](https://docs.oracle.com/en/java/javase/26/docs/api/java.base/java/io/FilterInputStream.html)

## Swift

- Swift’s official guidance assesses APIs at call sites and manages visibility by declaration, file, module or package. Use those principles to identify interfaces and real consumers, with access levels supported by the project. [API Design Guidelines](https://www.swift.org/documentation/api-design-guidelines/) · [Access Control](https://docs.swift.org/swift-book/documentation/the-swift-programming-language/accesscontrol/)
- Apple’s WWDC15 talk describes customizable behavior through protocol requirements and independent state through value semantics. The Swift language guide explains default implementations in protocol extensions and value semantics of structs and enums. The detail-page example applies these mechanisms where substitution and state require them. [Protocol-Oriented Programming in Swift](https://developer.apple.com/videos/play/wwdc2015/408/) · [Protocols](https://docs.swift.org/swift-book/documentation/the-swift-programming-language/protocols/) · [Structures and Classes](https://docs.swift.org/swift-book/documentation/the-swift-programming-language/classesandstructures/)
- Apple’s WWDC23 talk starts performance work with measurement. Its `DogView` example narrows view inputs to reduce unrelated updates. The example’s colocation advice derives from responsibility and visibility. [Demystify SwiftUI performance](https://developer.apple.com/videos/play/wwdc2023/10160/)
- Apple’s SwiftUI data model uses Observation to track model properties a view actually reads. The feature is available starting with platform versions including iOS 17 and macOS 14. Adoption depends on supported versions and existing data flow. [Managing model data in your app](https://developer.apple.com/documentation/swiftui/managing-model-data-in-your-app)

## Kotlin

- Kotlin guidance groups source by semantic relationship, controls visibility by file and module, and uses structured concurrency to explain parent/child tasks and cancellation. Apply those principles to real boundaries. Upstream length guidance and example dependency versions are contextual. [Coding Conventions](https://kotlinlang.org/docs/coding-conventions.html#source-file-organization) · [Visibility modifiers](https://kotlinlang.org/docs/visibility-modifiers.html) · [Coroutines basics](https://kotlinlang.org/docs/coroutines-basics.html#coroutine-scope-and-structured-concurrency)
- The Kotlin documentation explains top-level functions, sealed types, exhaustive `when` expressions and forwarding interface members with `by`. Consider actual states, call paths, forwarding benefit and language version. [Functions](https://kotlinlang.org/docs/functions.html#function-scope) · [Sealed classes and interfaces](https://kotlinlang.org/docs/sealed-classes.html) · [Delegation](https://kotlinlang.org/docs/delegation.html)
- Android recommends Jetpack `ViewModel` at screen level where its benefits apply and plain state holders for reusable components. Consider ownership, lifecycle and the project framework version. [Recommendations for Android architecture](https://developer.android.com/topic/architecture/recommendations)
- The Now in Android sample is pinned at `2982e63cb691ad49cd009aab43dc206fee6699c2` (Apache-2.0). The “For You” example traces navigation, state collection, events, repository writes and bookmark-state tests. It illustrates source organization within one responsibility and write ownership across Android lifecycles. [Navigation entry](https://github.com/android/nowinandroid/blob/2982e63cb691ad49cd009aab43dc206fee6699c2/feature/foryou/impl/src/main/kotlin/com/google/samples/apps/nowinandroid/feature/foryou/impl/navigation/ForYouEntryProvider.kt) · [ForYouScreen.kt](https://github.com/android/nowinandroid/blob/2982e63cb691ad49cd009aab43dc206fee6699c2/feature/foryou/impl/src/main/kotlin/com/google/samples/apps/nowinandroid/feature/foryou/impl/ForYouScreen.kt) · [ForYouViewModel.kt](https://github.com/android/nowinandroid/blob/2982e63cb691ad49cd009aab43dc206fee6699c2/feature/foryou/impl/src/main/kotlin/com/google/samples/apps/nowinandroid/feature/foryou/impl/ForYouViewModel.kt) · [ForYouViewModelTest.kt](https://github.com/android/nowinandroid/blob/2982e63cb691ad49cd009aab43dc206fee6699c2/feature/foryou/impl/src/test/kotlin/com/google/samples/apps/nowinandroid/feature/foryou/impl/ForYouViewModelTest.kt) · [LICENSE](https://github.com/android/nowinandroid/blob/2982e63cb691ad49cd009aab43dc206fee6699c2/LICENSE)

## Python

- PEP 8 explains public and internal interfaces and PEP 257 documents calling contracts in docstrings. Follow the project’s export and documentation conventions and check actual consumers. [PEP 8 Public and Internal Interfaces](https://peps.python.org/pep-0008/#public-and-internal-interfaces) · [PEP 257 Multi-line Docstrings](https://peps.python.org/pep-0257/#multi-line-docstrings)
- The Python tutorial uses modules to organize and reuse definitions. The language reference describes scoped context management through `with`. PEP 544 defines static structural subtyping and its runtime limits. Adoption depends on existing type checks and calling contracts. [Modules](https://docs.python.org/3/tutorial/modules.html) · [The with statement](https://docs.python.org/3/reference/compound_stmts.html#the-with-statement) · [PEP 544](https://peps.python.org/pep-0544/)
- The FastAPI multi-file tutorial is pinned at `b2831196bfee3eb9ce303a3c6440f2a104832954` (MIT). It demonstrates the application entry wiring routes and dependencies, and HTTP route contracts exercised by `TestClient`. Grouping and dependency declarations are FastAPI-specific. In-memory data and tokens are examples. [Official tutorial](https://fastapi.tiangolo.com/tutorial/bigger-applications/) · [main.py](https://github.com/fastapi/fastapi/blob/b2831196bfee3eb9ce303a3c6440f2a104832954/docs_src/bigger_applications/app/main.py) · [items.py](https://github.com/fastapi/fastapi/blob/b2831196bfee3eb9ce303a3c6440f2a104832954/docs_src/bigger_applications/app/routers/items.py) · [HTTP entry point tests](https://github.com/fastapi/fastapi/blob/b2831196bfee3eb9ce303a3c6440f2a104832954/tests/test_tutorial/test_bigger_applications/test_main.py) · [LICENSE](https://github.com/fastapi/fastapi/blob/b2831196bfee3eb9ce303a3c6440f2a104832954/LICENSE)
- The pytest fixture guide is pinned at `36eed6b7b0eb59760fc4b33e90bdaac5057388f0` (MIT). Its safe teardown example separates setup and cleanup by resource. Fixture syntax and scopes are specific to pytest. [Official guide](https://docs.pytest.org/en/stable/how-to/fixtures.html#safe-fixture-structure) · [Pinned example](https://github.com/pytest-dev/pytest/blob/36eed6b7b0eb59760fc4b33e90bdaac5057388f0/doc/en/how-to/fixtures.rst#L880) · [LICENSE](https://github.com/pytest-dev/pytest/blob/36eed6b7b0eb59760fc4b33e90bdaac5057388f0/LICENSE)

## Go

- Go’s module layout guide covers packages, commands and `internal`. Effective Go explains implicit satisfaction through method sets and small interfaces. Go’s code review guidance derives method scope from users of the interface and allows implementers to return concrete types. [Organizing a Go module](https://go.dev/doc/modules/layout) · [Effective Go · Interfaces](https://go.dev/doc/effective_go#interfaces) · [Go Code Review Comments · Interfaces](https://go.dev/wiki/CodeReviewComments#interfaces)
- The official Go blog covers returned `error` values, diagnostic context and the API compatibility commitments of wrapping errors. [Error handling and Go](https://go.dev/blog/error-handling-and-go) · [Working with Errors in Go 1.13](https://go.dev/blog/go1.13-errors#Whether_to_Wrap)

## Local sampling and maintenance

Applicability has been checked against project standards and real modules/tests across different stacks.
Specific projects, source locations and session evidence remain in task handoffs. They are not prerequisites
for using this Skill. Do not copy business rules or machine paths, or infer a universal framework, version or
visual style from examples.

For later updates, check the provenance and license declarations of the files actually adopted. If copying
third-party text/code, retain the applicable license and attribution for that version. Current content introduces
no mandatory TDD, additional review, commit or release process.
