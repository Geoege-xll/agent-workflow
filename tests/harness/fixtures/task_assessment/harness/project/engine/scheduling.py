def ready(dependencies: dict[str, set[str]], completed: set[str]) -> list[str]:
    return sorted(name for name, needs in dependencies.items() if name not in completed and needs <= completed)
