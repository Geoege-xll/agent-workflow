# Swift architecture examples

Consult this reference for type, module or state boundaries in a Swift task. See [architecture and incremental evolution](architecture.md) and [official sources](sources.md#swift).

## When protocols and value types fit

- Group related fields in a `struct` when data should travel independently. Model a finite set of exclusive states with an `enum` and associated values so detail data exists only on success. If a member holds a mutable reference, check whether copies still share state. Use existing reference types and state owners for shared identity or framework-managed lifecycles.
- Let callers depend on a small `protocol` when there is a real substitution point. Declare customizable behavior called through the protocol as a requirement, optionally with a default implementation in an extension. A same-named method declared only in an extension is a helper selected through the extension when called on a protocol-typed value. Use a concrete type or function directly for a single stable implementation.
- For a detail page with real production support for network and local loading, a protocol can express shared loading and error semantics. Verify from the actual entry that both implementations update the same page state and that calls through the protocol use the intended implementation. For one loading mode, call the existing loader directly and use value types for loading, success and failure.

## View dependencies in a SwiftUI detail page

In Apple’s WWDC `DogView` example, the view passes name, breed and image separately to `DogHeader` and `ScalableDogImage`, making each subview’s dependencies visible at its call site. A header, image view and small display helpers serving and changing with one detail page can remain as `private` view types in one `DetailView.swift`. If another page needs the same image interaction, confirm matching inputs, failure behavior and resource lifecycle before extracting it. Choose file location by responsibility and callers. Apple’s talk concerns SwiftUI update dependencies and measurement.

- Expose entry points only to callers that need them. An application module can use `internal` for a page entry and `private` for single-file visual details. For actual cross-module use, select visibility appropriate to the Swift version and package structure. Read argument labels at a real call site and describe input, output, errors, cancellation and meaningful side effects.
- A page can own local state such as expanded items and pass only necessary data and actions to small views. For detail refresh, use the existing model or service. Specify who owns and cancels the task, publishes the result and returns failure to the page.
- From the real navigation entry, verify detail display and applicable failure and retry behavior. For asynchronous navigation, check whether an old response overwrites a new page. For splits intended to reduce frequent or expensive updates, measure before and after on the same device or simulator with the same interactions.
