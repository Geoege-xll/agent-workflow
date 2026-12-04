# Kotlin architecture examples

Consult this reference when a Kotlin task requires decisions about source organization, public interfaces or coroutine ownership. See [architecture and incremental evolution](architecture.md) and [official and pinned upstream sources](sources.md#kotlin).

## Express responsibilities with functions, sealed types and delegation

- Prefer functions colocated with the owning business logic for stateless mapping, conversion and validation. For a finite set of states with distinct data, use a `sealed class` or `sealed interface` supported by the project version. For example, a successful load holds content and a failure holds recovery information. Handle branches with an exhaustive `when` and verify success, failure display or retry from the actual entry point.
- When multiple operations of an existing interface need forwarding and only a few behaviors differ, consider delegation with `by`. Compose concrete functions or objects directly for simple calls. With delegation, check both direct calls to an overridden method and calls the delegate makes to its own methods.

## Organize implementation around callers and coroutine lifecycles

- Keep closely related types and functions in one file. Short mappings or extensions for one caller can be file-`private`. When sharing behavior with matching input, output and failure semantics, select module `internal` or existing cross-module entry points according to actual callers.
- In projects already using coroutines, complete suspending calls in a clearly owned scope. Preserve waiting, cancellation and failure handling on the interface when callers need them. Transfer work that must outlive the caller to an existing long-lived task owner with explicit termination and failure handling. When concurrency changes, check real entry points for duplicate writes, late results or unreleased resources after cancellation or child failure.

## Android platform example

The Now in Android “For You” navigation entry calls `ForYouScreen`. The entry collects `ForYouViewModel` state and passes state and events to an `internal` overload in the same file. Bookmark events call `updateNewsResourceSaved`. The `ViewModel` calls `UserDataRepository` in `viewModelScope`, and existing tests observe bookmark and unbookmark transitions through a repository double. Rendering and small display helpers can stay with the screen. When changing this chain, check the contracted write-failure behavior and what happens after leaving the screen through that same entry point. Compose, `ViewModel`, dependency injection and the Gradle module layout belong to that Android project.
