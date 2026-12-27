"""Core domain exceptions and exclusive-resource rules for C+ session orchestration."""

from __future__ import annotations

import re


from lib.runtime.contracts import TaskGraphError, require
from lib.runtime.scope_fields import SOLUTION_GATE_RE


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
