"""共享输入、原件校验和维护恢复的异常合同。"""

import errno
from enum import StrEnum


class Fault(StrEnum):
    CONTRACT = "contract_invalid"
    PERMISSION = "permission_denied"
    NATIVE_PERMISSION = "native_role_permission_invalid"
    SIZE = "record_size_limit"
    HANDOFF_SIZE = "handoff_size_limit"
    PENDING = "native_evidence_pending"
    RECEIPT = "native_receipt_invalid"
    DUPLICATE = "native_receipt_ambiguous"
    BUSY = "resource_busy"
    CHANGED = "original_changed"
    MISSING = "original_missing"
    CORRUPT = "original_invalid"
    INCOMPATIBLE = "runtime_incompatible"
    COMPONENT_CONFLICT = "component_version_conflict"
    COMPONENT_REGISTRY = "invalid_registry"
    COMPONENT_PERMISSIONS = "component_permissions"
    AUTHORIZATION = "authorization_required"
    IO = "io_failure"


_NEXT = {
    Fault.CONTRACT: "inspect_original_contract",
    Fault.PERMISSION: "doctor_permissions",
    Fault.NATIVE_PERMISSION: "verify_original_role_and_stop",
    Fault.SIZE: "inspect_preserved_original",
    Fault.HANDOFF_SIZE: "recover_original_reservation",
    Fault.PENDING: "observe_original_native_completion",
    Fault.RECEIPT: "verify_original_receipts",
    Fault.DUPLICATE: "verify_original_command_groups",
    Fault.BUSY: "verify_original_process_stop",
    Fault.CHANGED: "repeat_read_only_preflight",
    Fault.MISSING: "locate_original_evidence",
    Fault.CORRUPT: "preserve_and_inspect_original",
    Fault.INCOMPATIBLE: "use_verified_compatible_runtime",
    Fault.COMPONENT_CONFLICT: "locate_verified_component_release",
    Fault.COMPONENT_REGISTRY: "verify_original_component_inventory",
    Fault.COMPONENT_PERMISSIONS: "doctor_permissions",
    Fault.AUTHORIZATION: "request_native_user_decision",
    Fault.IO: "doctor_storage",
}

class TaskGraphError(ValueError):
    """Session authorization, resource guard, or workflow contract violation."""

    def __init__(self, message, *, code=Fault.CONTRACT):
        super().__init__(message)
        self.code = code


def require(condition, message, *, code=Fault.CONTRACT):
    if not condition:
        raise TaskGraphError(message, code=code)


def fault_details(error):
    """Classify typed causes and system error numbers; never parse human messages."""
    code = None
    number = None
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, OSError):
            number = error.errno
            if isinstance(error, BlockingIOError):
                code = Fault.BUSY
            elif number in (errno.EACCES, errno.EPERM, errno.EROFS):
                code = Fault.PERMISSION
            elif isinstance(error, FileNotFoundError):
                code = Fault.MISSING
            else:
                code = Fault.IO
            break
        try:
            declared = Fault(getattr(error, "code", Fault.CONTRACT))
        except (ValueError, TypeError):
            declared = Fault.CONTRACT
        if declared != Fault.CONTRACT:
            code = declared
            break
        error = error.__cause__
    code = code or Fault.CONTRACT
    result = {"code": str(code), "next_action": _NEXT[code]}
    if number is not None:
        result["errno"] = number
    return result
