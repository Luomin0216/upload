"""Operator-controlled, text-only Skill profiles; never load from the target repo."""
import hashlib
import json
import re
from pathlib import Path

DEPLOYMENT = Path(__file__).resolve().parent
MODES = {"consult", "plan", "fix"}
NAME = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
MAX_SKILL_BYTES = 16 * 1024
MAX_PROFILE_BYTES = 48 * 1024


class SkillProfileError(RuntimeError):
    """Bounded gateway-owned messages; never expose raw skill content."""


def read_profile(mode, deployment=DEPLOYMENT):
    if mode not in MODES:
        raise SkillProfileError("Unknown Skill profile mode")
    deployment = Path(deployment)
    try:
        config_path = deployment / "skills.json"
        skills_dir = deployment / "skills"
        if config_path.is_symlink() or skills_dir.is_symlink():
            raise SkillProfileError("Skill config or directory cannot be a symlink")
        if config_path.stat().st_size > 65536:
            raise SkillProfileError("Skill profile config too large")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or set(config) != MODES:
            raise SkillProfileError("skills.json must define consult, plan and fix")
        names = config[mode]
        if (
            not isinstance(names, list) or not 1 <= len(names) <= 8
            or any(not isinstance(n, str) or len(n) > 64 or not NAME.fullmatch(n) for n in names)
            or len(set(names)) != len(names)
        ):
            raise SkillProfileError("Skill profile must contain 1-8 unique valid names")
        files = []
        total = 0
        digest = hashlib.sha256()
        for name in names:
            folder = skills_dir / name
            source = folder / "SKILL.md"
            if folder.is_symlink() or source.is_symlink() or not source.is_file():
                raise SkillProfileError("Selected Skill is missing or linked: " + name)
            # First release intentionally supports only reviewed text-only packages.
            if any(x.name != "SKILL.md" for x in folder.iterdir()):
                raise SkillProfileError("Selected Skill requires unsupported extra resources: " + name)
            if source.stat().st_size > MAX_SKILL_BYTES:
                raise SkillProfileError("Selected Skill too large: " + name)
            data = source.read_bytes()
            total += len(data)
            if not data.strip() or len(data) > MAX_SKILL_BYTES or total > MAX_PROFILE_BYTES:
                raise SkillProfileError("Skill text missing or profile size limit exceeded")
            data.decode("utf-8")  # fail on invalid UTF-8 before launching the agent
            if b"!`" in data:
                raise SkillProfileError("Dynamic shell interpolation is disabled: " + name)
            digest.update(name.encode() + b"\0" + data + b"\0")
            files.append((name, data))
        return {"mode": mode, "names": names, "sha256": digest.hexdigest()}, files
    except (OSError, UnicodeError, ValueError) as exc:
        raise SkillProfileError("Cannot load Skill profile; inspect skills.json and selected SKILL.md files (" + type(exc).__name__ + ")") from None


def snapshot_profile(mode, dest, deployment=DEPLOYMENT, extras=()):
    """Copy only the selected, approved textual skills into a per-job read-only mount."""
    profile, files = read_profile(mode, deployment)
    if extras:
        files.extend(extras)
        names=[name for name,_ in files]
        if (mode!="consult" or len(names)>8 or len(set(names))!=len(names)
                or sum(len(data) for _,data in files)>MAX_PROFILE_BYTES):
            raise SkillProfileError("Private skill profile conflict or size limit exceeded")
        digest=hashlib.sha256()
        for name,data in files:
            if not NAME.fullmatch(name) or len(name)>64 or not 0<len(data)<=MAX_SKILL_BYTES or b"!`" in data:
                raise SkillProfileError("Invalid private skill")
            digest.update(name.encode()+b"\0"+data+b"\0")
        profile=dict(mode=mode,names=names,sha256=digest.hexdigest())
    dest = Path(dest)
    try:
        dest.mkdir(mode=0o755)
        dest.chmod(0o755)
        for name, data in files:
            folder = dest / name
            folder.mkdir(mode=0o755)
            folder.chmod(0o755)
            path = folder / "SKILL.md"
            path.write_bytes(data)
            path.chmod(0o644)
        manifest = dest / "profile.json"
        manifest.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
        manifest.chmod(0o644)
    except OSError:
        raise SkillProfileError("Could not snapshot selected Skills") from None
    return profile


if __name__ == "__main__":
    # Local operator preview: no model, no GitCode writes, no skill contents.
    for mode in ("consult", "plan", "fix"):
        profile, _ = read_profile(mode)
        print(f"{mode}: {', '.join(profile['names'])} (sha256={profile['sha256'][:12]})")
