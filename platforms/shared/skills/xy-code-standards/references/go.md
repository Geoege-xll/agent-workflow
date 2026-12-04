# Go architecture examples

Consult this reference when a Go task requires a package, caller interface or error boundary decision. See [architecture and incremental evolution](architecture.md) for the general approach and [sources](sources.md#go) for official guidance.

## Determine public boundaries from packages and call sites

- Organize packages by actual import relationships. Keep command startup and argument wiring in the existing `main` entry and related implementation in one package. Use `internal` only when the module layout and import restrictions warrant it. A stable single implementation can use concrete types or functions directly.
- When different sources share behavior a caller actually needs, prefer an existing small interface such as `io.Reader`. Define a new interface from methods its consumer actually uses. Types satisfy interfaces implicitly through method sets. Constructors can still return concrete types.

## File input and error handling

- For example, an import command can open a file with `os.Open`, check the open error and `defer` closing it in the owning scope. If standard input is also supported, the parser can accept `io.Reader` while the caller manages the connection or file lifecycle. Check read and parse errors explicitly and add necessary operation context under the project contract.
- If the public contract allows callers to recognize an underlying error with `errors.Is` and the supported version provides it, use `%w` to preserve the cause. Recognizable errors become part of the API. Follow the existing contract when deciding what to expose. Through the real entry, check valid, missing and invalid files and confirm that a file opened by the entry is released after parsing ends.
