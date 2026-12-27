"""Publish only the most recent project/role observation. Never read it as authority."""
import json
import os
import secrets
import stat
import time

from lib.harness.dispatch import session_roles
from lib.skills import role_selection


def contract():
    # Import from this running module's distribution, even when replaying retained role assets.
    if session_roles.packaged_host() is None:
        from native_config import preference_contract as api
    else:
        from plugins import dispatch_preferences as api
    return api


def destination(root, host, selector):
    return contract().feedback_path(host, selector, root)


def _replace(path, raw):
    # Keep editable preferences outside this directory. Do not follow links or
    # replace somebody else's file if a previously valid location was swapped.
    api = contract()
    fds, links = api._open_directory(path.parent.parent)
    try:
        base = fds[-1]
        try:
            os.mkdir(path.parent.name, 0o700, dir_fd=base)
        except FileExistsError:
            pass
        folder = os.open(path.parent.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base)
        fds.append(folder)
        info = os.fstat(folder)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe feedback directory")
        links.append((base, path.parent.name, (info.st_dev, info.st_ino)))
        try:
            prior = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISREG(prior.st_mode) or prior.st_nlink != 1
                    or prior.st_uid != os.getuid() or prior.st_mode & 0o077):
                raise ValueError("unsafe feedback record")
        tmp = "." + secrets.token_hex(16)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            api._check_links(links)
            os.replace(tmp, path.name, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            try:
                os.unlink(tmp, dir_fd=folder)
            except FileNotFoundError:
                pass
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _skill_summary(profile, observed):
    if "skill_groups" not in profile:
        return {}  # A session opened before categorized routing has no source evidence.
    sources = profile["skill_sources"]
    additional = observed.get("supplemental_sources", {})
    if (not isinstance(sources, dict) or not isinstance(additional, dict)
            or set(sources) != set(profile["skills"])
            or set(additional) != set(observed.get("supplemental_read", []))):
        raise ValueError("incomplete Skill source metadata")
    commands = set(profile.get("skill_commands", {}))
    verified = observed.get("skill_commands_verified", [])
    # The scoped validator is bound at dispatch even without an explicit Skill mapping.
    if (profile.get("role") == "xy-uiux" and "xy-prototype-verify" in profile["skills"]
            and "xy-prototype-verify" in verified):
        commands.add("xy-prototype-verify")
    # Only names and fixed source labels cross this boundary. Never publish commands or paths.
    summary = dict(skill_groups=profile["skill_groups"], skill_sources={**sources, **additional},
                   supplemental_read=observed.get("supplemental_read", []),
                   skill_commands=sorted(commands), skill_commands_verified=verified)
    for key in ("optional_unavailable", "missing_skill"):
        if key in profile:
            summary[key] = profile[key]
    return summary


def report_missing(root, pm, task, kind, mode, missing=None):
    """A failed resolution has no runtime observation or trustworthy source attribution."""
    try:
        from lib.skills import bound_skills as session_skills
        host = pm.partition(":")[0]
        role = role_selection._role(root, task, kind)
        selector = role if host == "codex" else "xy-workflow:" + role
        groups = session_skills.groups(task, role, kind)
        skills = [name for names in groups.values() for name in names]
        profile = dict(host=host, selector=selector, mode=mode, skills=skills,
                       skill_groups=groups, skill_sources=dict.fromkeys(skills, "unknown"))
        if missing in skills:
            profile["missing_skill"] = missing
        return report(root, profile, "skill_missing")
    except Exception:
        # This runs while another exception is active. Preserve the original blocker.
        return "unavailable"


def report(root, profile, reason, observation=None):
    observed = observation if isinstance(observation, dict) else {}
    status = "blocked"
    if reason == "requested":
        status = "requested"
    elif reason == "awaiting_result":
        status = "unverified"
    elif reason == "verified":
        status = "verified" if observed.get("model") and observed.get("effort") else "unverified"
    try:
        row = contract().validate_feedback(dict(
            mode=profile["mode"], timestamp=int(time.time()), status=status, reason=reason,
            requested_model=profile.get("model"), requested_effort=profile.get("effort"),
            model=observed.get("model"), effort=observed.get("effort"),
            skills=profile["skills"], skills_read=observed.get("skills_read", []),
            role_verified=observed.get("role_verified") is True,
            **_skill_summary(profile, observed)))
        path = destination(root, profile["host"], profile["selector"])
        _replace(path, json.dumps(row, sort_keys=True).encode())
        return status
    except (ValueError, KeyError, ImportError, OSError, TypeError, RuntimeError):
        # A display failure must never unwind an already persisted delivery.
        return "unavailable"

