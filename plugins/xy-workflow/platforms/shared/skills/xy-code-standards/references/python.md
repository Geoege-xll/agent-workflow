# Python architecture examples

Consult this reference when a Python task requires decisions about import interfaces, splitting entry points or releasing resources. See [architecture and incremental evolution](architecture.md) and [official and pinned upstream sources](sources.md#python).

## Organize logic with modules and functions and manage resources by scope

- Prefer composing module functions when calls share no mutable state. An import entry can pass a file to a parser inside `with open(...)`. The scope closes it on success or exception. For an already-open file supplied by a caller, follow the public ownership contract. Verify valid input and parse failure through the entry point and confirm resources it opened are released in both cases.
- If the project already checks static types and multiple sources need the same structural contract, consider `typing.Protocol` with only the members consumers need. For a parser that calls only `read()`, first check whether existing annotations express the required signature. Runtime validation of external data format and content still follows the business contract.

## Confirm boundaries through actual imports or entry points

- Inspect external callers’ import paths, keyword arguments and documentation. Follow existing public export conventions, using `__all__` for explicit public names when needed and a leading underscore for internal implementation. Keep small parse, transform and validation functions in their owning module. Assess migration impact before moving an internal path that real callers use. Under PEP 257, document public inputs, return values, exceptions, calling restrictions and observable side effects.
- Existing FastAPI projects can consult the multi-file tutorial. The application entry in `main.py` wires `items.router`, routes declare prefixes and dependencies, and `TestClient` verifies success, missing resources and missing request dependencies through the application routes. Real persistence uses the project’s existing business or data boundary for transactions and rollback. Verify caller-visible status and response through HTTP. The tutorial’s in-memory dictionary and token illustrate framework wiring.
- Existing pytest projects can split fixtures by actual resource lifecycle. A table or write that needs independent cleanup must have an owner. If a later setup step fails, the fixture responsible for earlier resources can still release them. Verify setup or test failure and check that supported retries execute in a clean, isolated state. Keep simple data close to the tests and retain the project’s runner and database strategy.
