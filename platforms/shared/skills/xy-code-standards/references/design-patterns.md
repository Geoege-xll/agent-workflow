# Design pattern examples

Choose among these twelve original examples for the actual question. Assess the value of abstraction under `eng-common-013` in the [general engineering rules](rules.md) and check caller-visible outcomes through real entry points under `eng-common-009`. Implement locally when an existing entry point, local function or direct construction expresses the contract. For external input, state writes and resource release, see [boundary reasoning](boundary-reasoning.md). See [example sources](sources.md#design-pattern-examples) for attribution and adoption scope.

First confirm the architecture the project uses, actual dependencies, supported versions and approved scope. Prefer official recommendations applicable to the language, framework and version and extend existing boundaries as needed. Follow the existing project approval process to upgrade an SDK or change an agreed architecture.

For example, a SwiftUI project that supports Observation can let views observe their data models directly, or use MVVM when screen state needs its own organization. Android recommends Jetpack `ViewModel` for screen-level state when its benefits apply. Reusable components can use plain state-holder classes. See the platform sources for [Swift](sources.md#swift) and [Kotlin](sources.md#kotlin).

## Adapter

Two suppliers use different amount units and error codes for imported orders. Map external data and errors into the business contract at the import boundary, leaving business decisions to the import flow. For a single field conversion at one call site, an existing mapping function suffices. Verify through the real import entry point that different representations of the same amount produce equivalent results, invalid data is rejected before writing, and external failures follow the project error contract. `eng-common-008`, `eng-common-010`

## Strategy

A task list supports sorting by due date or priority. When ordering rules evolve independently or serve multiple entry points, pass functions with the same comparison contract to the sorting entry. Implement fixed ordering or a clear local branch directly. From the actual list entry point, check both orders, ties, defaults and the response to invalid sort parameters.

## State machine

A state machine describes states, events and legal transitions. The GoF State pattern encapsulates state-dependent behavior in separate objects when that behavior needs to evolve independently. A background job that only needs centralized handling for completion, failure and cancellation can use an enum and a local event handler.

Follow the failure path for a confirmed execution failure. When a result write times out with unknown commit status, report the pending confirmation under the project contract, then query the authority or use supported idempotent recovery with the same operation identifier. Reject a late completion when cancellation is confirmed and the contract establishes no write occurred. If cancellation is only requested or write outcome is unknown, first check authoritative state and handle committed results under the project contract.

Through execution and retry entry points, check outcomes when completion, failure and cancellation interleave with commits. On duplicate delivery, verify that only one business outcome is committed. Enforce deduplication through project transactions, conditional writes or idempotency mechanisms. `eng-common-017`, `eng-common-025`, `eng-common-026`

## Factory

If several export entries select a writer by format and each export needs a separate mutable instance, use a factory. The existing startup entry point composes the storage client and configuration, and the owning scope manages resources. Construct and pass a simple fixed implementation directly. Check actual startup and export for output, invalid configuration or format errors, isolation between consecutive exports, and release of the current output stream on failure. `eng-common-010`, `eng-common-017`

## Facade

If both a page and a command fetch, render and deliver a report, one download entry point can coordinate those steps while existing services validate business rules. Reuse a service call that already covers the operation. Through the actual download entry, check file contents and the error returned when template loading fails.

## Decorator

When different import flows optionally count bytes, wrap their existing reader, count bytes as they are read and forward data and errors according to the original contract. A local counter suffices for one entry point. Through the actual reader, check data and byte count and confirm that the underlying stream is released as agreed on failure. `eng-common-017`

## Observer

When list and statistics modules both respond to inventory updates, the inventory module can publish a notification. Each subscriber refreshes itself and unsubscribes at the end of its lifecycle. Call a single fixed downstream action directly. From the actual inventory update entry point, verify both subscribers receive the notification. Unsubscribe one and trigger another update to confirm it receives no more notifications. `eng-common-017`, `eng-common-025`

## Chain of responsibility

When uploads check file type, size and quota in order and entry points combine different checks, compose an ordered chain in which each handler continues or rejects. Call the checks sequentially if the order is fixed and used once. Upload a file that violates multiple limits through the real entry point and verify the first contracted error. A type rejection must stop the flow before quota lookup or writing.

## Command

When menus and shortcuts both queue a file move, package the source and destination as a command. Let the existing executor verify permission and commit the move. Call the service directly for an immediate action when sufficient. Execute from the menu or shortcut and check destination, permission failure feedback and the actual write. If undo is promised, also verify the restored location and destination conflicts. `eng-common-026`

## Builder

When report columns, groups and export options are chosen in stages and have cross-option constraints, a builder can collect parameters and validate the final request. Construct fixed requests directly when all parameters are available at once. At the real report entry point verify column and grouping output and that enabling grouping without a grouping column fails before querying.

## Composite

To count files through a single entry point for documents and directories, let a document return its own count and a directory aggregate its children with the same operation. Process a flat document list directly. From the actual directory entry, verify counts for an empty directory and nested directories with mixed documents and subdirectories.

## Proxy

When several download entries use one proxy for storage, let it reuse the project authorization check before forwarding. Call an existing download service directly if it already validates these requests centrally. Through a real download entry, verify permitted requests get the document and unauthorized requests are rejected. For a caching proxy, prepare documents with the same ID but different contents in two tenants, each authorized for its own document. Fill the cache by downloading from both tenants, then repeat or reverse the order. Verify each response contains the correct tenant’s content and an unauthorized cache hit is denied before returning data. `eng-common-015`, `eng-common-025`
