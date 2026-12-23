"""Conservative authorization mapping for GitCode's documented member APIs."""
import re

ACTOR_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")
ROLE_LEVEL = {"browser": 1, "participant": 2, "developer": 3, "maintainer": 4, "administrator": 5}
MIN_LEVEL = {"consult": 1, "plan": 2, "fix": 4}
CN_ROLE = {"浏览者":"browser", "参与者":"participant", "开发者":"developer",
           "维护者":"maintainer", "管理员":"administrator"}
EN_ROLE = {name: name for name in ROLE_LEVEL}
EN_ROLE.update({"viewer":"browser", "admin":"administrator", "owner":"administrator"})
LEGACY_ROLE = {"pull":"participant", "push":"developer", "admin":"maintainer"}
LEGACY_CAP = {"pull":2, "push":3, "admin":5}


class PermissionResponseError(ValueError):
    """Do not include remote response bodies, identities or credentials."""


def actor_valid(actor):
    return isinstance(actor, str) and bool(ACTOR_RE.fullmatch(actor))


def identity_matches(data, actor):
    values = [data[k] for k in ("login", "username") if k in data and data[k] not in (None, "")]
    return bool(values) and all(isinstance(value, str) and value == actor for value in values)


def membership_confirmed(data, actor):
    # GitCode's membership check may produce an empty successful body; the
    # generic CLI turns that into {}. Also recognize explicit 2xx messages.
    if data == {} or data is True:
        return True
    if data is False:
        return False
    if isinstance(data, dict):
        if "message" in data:
            message = data["message"]
            if not isinstance(message, str):
                raise PermissionResponseError("Unrecognized membership message")
            normalized = message.strip().lower()
            if normalized in {"404 not found", "not found", "not a member"}:
                return False
            if normalized in {"200 ok", "204 no content"}:
                return True
            raise PermissionResponseError("Unrecognized membership message")
        if identity_matches(data, actor):
            return True
    raise PermissionResponseError("Unrecognized membership response")


def project_role(permission, actor):
    if permission is None:
        return "non_member"
    if not isinstance(permission, dict) or not identity_matches(permission, actor):
        raise PermissionResponseError("Permission response identity does not match triggering user")
    state = permission.get("state")
    if isinstance(state, str) and state.strip().lower() in {
        "blocked", "disabled", "inactive", "pending", "invited", "removed", "suspended", "deleted", "banned",
    }:
        return "non_member"
    # A named custom/unknown role is not treated as a standard role merely
    # because its legacy permission field happens to say "admin".
    cn = permission.get("role_name_cn")
    en = permission.get("role_name")
    legacy = permission.get("permission")
    explicit = None
    if cn not in (None, ""):
        explicit = CN_ROLE.get(cn) if isinstance(cn, str) else None
        if explicit is None:
            return "unknown"
        if isinstance(en, str) and en.lower() in EN_ROLE:
            explicit = min((explicit, EN_ROLE[en.lower()]), key=ROLE_LEVEL.__getitem__)
    elif en not in (None, ""):
        explicit = EN_ROLE.get(en.lower()) if isinstance(en, str) else None
        if explicit is None:
            return "unknown"
    if legacy not in (None, ""):
        if not isinstance(legacy, str) or legacy not in LEGACY_ROLE:
            return "unknown"
        if explicit is None:
            return LEGACY_ROLE[legacy]
        if ROLE_LEVEL[explicit] > LEGACY_CAP[legacy]:
            return LEGACY_ROLE[legacy]  # never elevate on contradictory metadata
    return explicit or "unknown"


def role_allows(role, mode):
    return mode in MIN_LEVEL and ROLE_LEVEL.get(role, 0) >= MIN_LEVEL[mode]
