"""只读咨询的项目输入与已选设计参考原件授权。"""
import re
import shlex
from pathlib import Path

from lib.runtime import record_io as records
from lib.runtime.contracts import require
from lib.runtime.safe_text import read_file
from lib.hosts.factory import packaged_host


def consultation_input(profile, workspace, path, *, active_package, package=None):
    """Allow scoped project facts and same-package guidance for selected built-ins."""
    from lib.skills import bound_skills as session_skills
    if not isinstance(path, str) or not path or path.startswith("-") or not path.isprintable():
        return None
    base = Path(workspace)
    package = package or active_package
    target = base / path
    project_input = target.is_relative_to(base) and any(
        target.is_relative_to(base / item) for item in profile["consultation_inputs"])
    if not (target.is_relative_to(package) or project_input):
        return None
    if any(part.casefold() in {".git", ".."} for part in target.parts):
        return None
    if not target.is_file() or target.resolve() != target or target.stat().st_nlink != 1:
        return None
    if target.is_relative_to(package):
        relative = target.relative_to(package)
        if relative.is_relative_to("third_party/selected-skills"):
            # Only a locked original or its pinned Markdown references.
            from lib.skills.selected_skills import skill_path, read_selected_chunk
            original = Path(skill_path("xy-impeccable"))
            if "xy-impeccable" not in profile["skills"] or not relative.is_relative_to(original.parent):
                return None
            ref = None if relative == original else relative.relative_to(original.parent).as_posix()
            if ref and not re.fullmatch(r"reference/[\w-]+\.md", ref):
                return None
            page = read_selected_chunk(package, "xy-impeccable", 0, 4, reference=ref,
                                       verify_source=_design_verifier(package))
            require(records.digest(read_file(target)) == page["sha256"], "design source changed")
            return target, False
        packaged = packaged_host(active_package)
        if str(relative) in ("plugins/plugin-context.md", session_skills.policy(packaged)):
            if records.digest(read_file(target)) != profile["resources"].get(str(relative)):
                return None
            return target, False
        if not packaged and project_input and not any(relative.is_relative_to(folder) for folder in (
                "platforms/shared/skills", "plugins/selected-skills")):
            return target, True
        if target.suffix != ".md" or target.parent.name != "references":
            return None
        if not any(relative.parent == Path(session_skills.builtin_path(name, packaged)).parent / "references"
                   for name in profile["skills"] if name in session_skills.BUILTINS):
            return None
        if packaged:
            packaged_host(active_package, expected=profile["host"], resources=(str(relative),))
        if package != active_package and read_file(target) != read_file(active_package / relative):
            return None
        return target, False
    return target, True


def _design_verifier(package):
    if (package / "sources.json").exists():
        from plugins import source_pack
        require(package == source_pack.ROOT, "changed design reader source")
        return source_pack._selected_read_verifier()


def design_page(profile, package, command):
    """Reconstruct the trusted reader's page without evaluating transcript shell text."""
    if "xy-impeccable" not in profile["skills"] or not isinstance(command, str):
        return None
    from lib.skills.selected_skills import read_selected_chunk
    runtime, entry = str(package / "lib/python_runtime.sh"), str(package / "plugins/source_pack.py")
    prefixes = [f"bash {shlex.quote(runtime)} -B -X utf8 {shlex.quote(entry)} "]
    if not any(c in str(package) for c in '"$\x60\\!'):
        prefixes.append(f'bash "{runtime}" -B -X utf8 "{entry}" ')
    for prefix in prefixes:
        if not command.startswith(prefix):
            continue
        match = re.fullmatch(r"selected-skills read xy-impeccable --offset ([0-9]{1,9}) --length ([0-9]{1,5})"
                             r"(?: --reference (reference/[\w-]+\.md))?", command[len(prefix):])
        if match:
            return read_selected_chunk(package, "xy-impeccable", int(match[1]), int(match[2]),
                                       reference=match[3], verify_source=_design_verifier(package))
