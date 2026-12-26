"""Core domain exceptions and exclusive-resource rules for C+ session orchestration."""

from __future__ import annotations

import re


class TaskGraphError(ValueError):
    """Session authorization, resource guard, or workflow contract violation."""


def require(condition, message):
    if not condition:
        raise TaskGraphError(message)


# Names already frozen into approvals remain intact. A service handle describes
# access, not exclusive mutation. Unknown locks retain conservative protection.
_SHARED = re.compile(
    r"(?:^|:)(?:(?:(?:development|dev|local|test|testing)[-_])?"
    r"(?:db|database|mysql|postgres(?:ql)?|redis|cache|localhost|port[-_]?[0-9]+)"
    r"|(?:development|dev|local|test|testing)[-_:](?:service|api|server)"
    r"|(?:db|database|redis|cache|service|api|server)[-_:](?:development|dev|local|test|testing)"
    r"|(?:port|redis|localhost|mysql|postgres(?:ql)?):[0-9]+)\Z", re.I)


def exclusive_locks(locks):
    def shared(lock):
        parts = lock.split(":")
        if parts[0].casefold() in {"prototype", "file", "path"}:
            return True
        if any(word.casefold() in {"exclusive", "schema", "ddl", "migration", "table", "prod", "production"}
               for word in parts):
            return False
        return bool(_SHARED.search(lock))
    return sorted({lock for lock in locks if not shared(lock)})


SOLUTION_GATE_RE = re.compile(r"solution_approved:[a-z0-9][a-z0-9._-]*@[0-9a-f]{64}\Z")
