from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from thingflash.core.constants import (
    _MANIFEST_TEMPLATE,
    _NAME_RE,
    _REGION_RE,
    DEFAULT_ENVIRONMENT,
    DEFAULT_PROFILE,
    DEFAULT_REGION,
    DEFAULT_THING_TYPE,
    ENVIRONMENTS,
    GITIGNORE_ENTRY,
    MANIFEST_FILENAME,
    STATE_DIRNAME,
)
from thingflash.core.errors import AlreadyExistsError, ValidationError
from thingflash.core.naming import generate_prefix


@dataclass
class ProjectConfig:
    name: str
    region: str = DEFAULT_REGION
    thing_type: str = DEFAULT_THING_TYPE
    environment: str = DEFAULT_ENVIRONMENT
    profile: str = DEFAULT_PROFILE
    prefix: str | None = None

    def validate(self) -> None:
        if not _NAME_RE.match(self.name):
            raise ValidationError(
                f"Invalid project name: {self.name!r}",
                code="INVALID_NAME",
                hint="Use 1-63 chars: a-z, A-Z, 0-9, _ or -; start alphanumeric.",
            )
        if not _NAME_RE.match(self.thing_type):
            raise ValidationError(
                f"Invalid thing type: {self.thing_type!r}",
                code="INVALID_THING_TYPE",
                hint="Use 1-63 chars: a-z, A-Z, 0-9, _ or -; start alphanumeric.",
            )
        if not _REGION_RE.match(self.region):
            raise ValidationError(
                f"Invalid AWS region: {self.region!r}",
                code="INVALID_REGION",
                hint="Use an AWS region id such as us-east-1 or ap-northeast-2.",
            )
        if self.environment not in ENVIRONMENTS:
            raise ValidationError(
                f"Invalid environment: {self.environment!r}",
                code="INVALID_ENVIRONMENT",
                hint=f"Choose one of: {', '.join(ENVIRONMENTS)}.",
            )


@dataclass
class ScaffoldResult:
    project: str
    manifest_path: str
    state_dir: str
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def render_manifest(config: ProjectConfig) -> str:
    return _MANIFEST_TEMPLATE.format(
        name=config.name,
        environment=config.environment,
        region=config.region,
        profile=config.profile,
        thing_type=config.thing_type,
        prefix=config.prefix or generate_prefix(config.name),
    )


def init_project(
    config: ProjectConfig,
    *,
    root: Path | None = None,
    force: bool = False,
) -> ScaffoldResult:
    config.validate()
    root = root or Path.cwd()
    manifest_path = root / MANIFEST_FILENAME
    state_dir = root / STATE_DIRNAME

    result = ScaffoldResult(
        project=config.name,
        manifest_path=str(manifest_path),
        state_dir=str(state_dir),
    )

    _write_manifest(config, manifest_path, force=force, result=result)
    _ensure_state_dir(config, state_dir, result=result)
    _ensure_gitignore(root, result=result)
    return result


_PROFILE_LINE = re.compile(r"^(\s+profile:[ \t]*)(['\"]?)([^'\"\s#]+)\2([ \t]*(#.*)?)$")


def set_manifest_profile(manifest_path: Path, old: str, new: str) -> bool:
    """Point `aws.profile` in the manifest from `old` to `new`, changing only that line.

    Returns False (and leaves the file alone) unless exactly one `profile: <old>`
    line is found under the top-level `aws:` block and the result still loads.
    """
    from thingflash.core.manifest import load_manifest

    text = manifest_path.read_text()
    lines = text.splitlines(keepends=True)
    in_aws, hits = False, []
    for i, line in enumerate(lines):
        if line.strip() and not line[0].isspace():
            in_aws = line.rstrip() == "aws:"
            continue
        match = _PROFILE_LINE.match(line.rstrip("\r\n"))
        if in_aws and match and match.group(3) == old:
            hits.append((i, match))
    if len(hits) != 1:
        return False
    i, match = hits[0]
    ending = _line_ending(lines[i])
    lines[i] = f"{match.group(1)}{match.group(2)}{new}{match.group(2)}{match.group(4)}{ending}"
    manifest_path.write_text("".join(lines))
    try:
        ok = load_manifest(manifest_path).aws.profile == new
    except Exception:  # noqa: BLE001 - any failure means: put the original back
        ok = False
    if not ok:
        manifest_path.write_text(text)
    return ok


def _line_ending(line: str) -> str:
    return line[len(line.rstrip("\r\n")) :]


def _write_manifest(
    config: ProjectConfig, manifest_path: Path, *, force: bool, result: ScaffoldResult
) -> None:
    existed = manifest_path.exists()
    if existed and not force:
        raise AlreadyExistsError(
            f"{MANIFEST_FILENAME} already exists in this directory.",
            code="PROJECT_EXISTS",
            hint="Edit it directly, or re-run with --force to overwrite.",
        )
    manifest_path.write_text(render_manifest(config))
    (result.updated if existed else result.created).append(str(manifest_path))


def _ensure_state_dir(config: ProjectConfig, state_dir: Path, *, result: ScaffoldResult) -> None:
    if not state_dir.exists():
        state_dir.mkdir(parents=True)
        result.created.append(str(state_dir))
    state_file = state_dir / "state.json"
    existed = state_file.exists()
    state = {"version": 1, "project": config.name, "region": config.region}
    state_file.write_text(json.dumps(state, indent=2))
    (result.updated if existed else result.created).append(str(state_file))


def _ensure_gitignore(root: Path, *, result: ScaffoldResult) -> None:
    gitignore = root / ".gitignore"
    stripped = GITIGNORE_ENTRY.rstrip("/")
    if gitignore.exists():
        lines = [line.strip() for line in gitignore.read_text().splitlines()]
        if GITIGNORE_ENTRY in lines or stripped in lines:
            result.skipped.append(str(gitignore))
            return
        content = gitignore.read_text()
        if content and not content.endswith("\n"):
            content += "\n"
        gitignore.write_text(f"{content}{GITIGNORE_ENTRY}\n")
        result.updated.append(str(gitignore))
    else:
        gitignore.write_text(f"{GITIGNORE_ENTRY}\n")
        result.created.append(str(gitignore))


def to_dict(result: ScaffoldResult) -> dict[str, object]:
    return asdict(result)
