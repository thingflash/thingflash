from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from thingflash.aws import auth, bootstrap, iam, permissions, probe, sts
from thingflash.aws.session import (
    AWSConfigError,
    AWSSessionExpiredError,
    AWSUnavailableError,
    SimulateNotAllowedError,
    build_session,
)
from thingflash.core import tools
from thingflash.core.checks import Check
from thingflash.core.constants import (
    DEFAULT_REGION,
    FAIL,
    MANIFEST_FILENAME,
    OK,
    STATE_DIRNAME,
    WARN,
)
from thingflash.core.manifest import Manifest, load_manifest

__all__ = ["Check", "FAIL", "OK", "WARN"]

_MAX_DENIED_SHOWN = 5
_SSO_ROLE_PREFIX = "AWSReservedSSO_"


@dataclass
class _AwsTarget:
    profile: str | None
    region: str | None


@dataclass
class PermissionFix:
    principal_type: str
    principal_name: str
    policy_name: str
    policy_arn: str


def run_checks(
    root: Path | None = None,
    *,
    profile: str | None = None,
    region: str | None = None,
    skip_aws: bool = False,
) -> list[Check]:
    root = root or Path.cwd()
    manifest, manifest_check = _check_manifest(root)
    checks = [*tools.check_tools(), manifest_check, _check_state_dir(root)]

    if skip_aws:
        checks.append(Check("aws", WARN, "AWS checks skipped (--skip-aws)."))
        return checks

    checks.extend(check_aws(root, profile=profile, region=region, manifest=manifest))
    return checks


def check_aws(
    root: Path | None = None,
    *,
    profile: str | None = None,
    region: str | None = None,
    manifest: Manifest | None = None,
) -> list[Check]:
    if manifest is None:
        manifest, _ = _check_manifest(root or Path.cwd())
    target = _resolve_aws_target(manifest, profile, region)
    identity_check, session, identity = _check_aws_identity(target)
    checks = [identity_check]
    if session is not None and identity is not None:
        checks.append(check_auth(session, identity, target.region or DEFAULT_REGION))
    checks.append(_check_aws_permissions(session, identity, target.region))
    return checks


def check_auth(session: boto3.session.Session, identity: sts.Identity, region: str) -> Check:
    """How the credentials are held (login session, SSO, keys, role…) and the region."""
    info = auth.describe(session)
    label = info.label if info is not None else "unknown"
    detail = f"{label}, region {region}"
    if identity.arn.endswith(":root"):
        return Check(
            "aws-auth",
            WARN,
            f"account root user ({detail})",
            hint="Root can do anything and cannot be restricted. Create an IAM user with "
            "administrator access and run `thingflash login` with it.",
        )
    if info is not None and info.long_lived:
        return Check(
            "aws-auth",
            WARN,
            f"long-lived access keys ({detail})",
            hint="Consider `thingflash login`: short-lived credentials, no keys on disk.",
        )
    if info is not None and info.is_login_session:
        detail = f"login session, refreshes automatically, region {region}"
    return Check("aws-auth", OK, detail)


def find(checks: list[Check], name: str) -> Check | None:
    return next((c for c in checks if c.name == name), None)


def has_failures(checks: list[Check]) -> bool:
    return any(c.status == FAIL for c in checks)


def permissions_denied(checks: list[Check]) -> bool:
    return any(c.name == "aws-permissions" and c.status == FAIL for c in checks)


def permissions_need_fix(checks: list[Check]) -> bool:
    return any(c.name == "aws-permissions" and (c.status == FAIL or c.fixable) for c in checks)


def fix_permissions(
    root: Path | None = None,
    *,
    profile: str | None = None,
    region: str | None = None,
) -> PermissionFix:
    root = root or Path.cwd()
    manifest, _ = _check_manifest(root)
    target = _resolve_aws_target(manifest, profile, region)

    session = build_session(profile=target.profile, region=target.region)
    identity = sts.get_caller_identity(session)
    return attach_thingflash_policy(session, identity)


def attach_thingflash_policy(
    session: boto3.session.Session, identity: sts.Identity
) -> PermissionFix:
    """Create the ThingFlash policy (if missing) and attach it to the caller's user/role."""
    principal = sts.parse_principal(identity.arn)
    if principal is None or principal.is_root:
        raise AWSConfigError(
            f"Cannot attach a policy to this identity: {_short_arn(identity.arn)}.",
            hint="Attach the ThingFlash policy manually (see `thingflash permissions`).",
        )

    document = permissions.build_policy_document()
    policy_arn = iam.ensure_policy(
        session, permissions.POLICY_NAME, document, account=identity.account
    )
    iam.attach_policy(session, principal, policy_arn)
    return PermissionFix(
        principal_type=principal.type,
        principal_name=principal.name,
        policy_name=permissions.POLICY_NAME,
        policy_arn=policy_arn,
    )


def _check_manifest(root: Path) -> tuple[Manifest | None, Check]:
    path = root / MANIFEST_FILENAME
    if not path.exists():
        return None, Check(
            "manifest", FAIL, f"{MANIFEST_FILENAME} not found", hint="Run `thingflash init`."
        )
    try:
        manifest = load_manifest(path)
    except Exception as exc:  # noqa: BLE001 - surfaced as a doctor finding, not a crash
        return None, Check("manifest", FAIL, "manifest is invalid", hint=str(exc))
    return manifest, Check(
        "manifest", OK, f"{MANIFEST_FILENAME} valid (project: {manifest.metadata.name})"
    )


def _check_state_dir(root: Path) -> Check:
    path = root / STATE_DIRNAME
    if path.is_dir():
        return Check("state", OK, f"{STATE_DIRNAME}/ present")
    return Check(
        "state", WARN, f"{STATE_DIRNAME}/ missing", hint="It is created by `thingflash init`."
    )


def _resolve_aws_target(
    manifest: Manifest | None, cli_profile: str | None, cli_region: str | None
) -> _AwsTarget:
    profile = (
        cli_profile or (manifest.aws.profile if manifest else None) or os.environ.get("AWS_PROFILE")
    )
    region = (
        cli_region
        or (manifest.aws.region if manifest else None)
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or DEFAULT_REGION
    )
    return _AwsTarget(profile=profile, region=region)


def _check_aws_identity(
    target: _AwsTarget,
) -> tuple[Check, boto3.session.Session | None, sts.Identity | None]:
    try:
        session = build_session(profile=target.profile, region=target.region)
        identity = sts.get_caller_identity(session)
    except (AWSUnavailableError, AWSConfigError, AWSSessionExpiredError) as exc:
        return Check("aws-identity", WARN, exc.message, hint=exc.hint), None, None
    detail = f"account {identity.account} ({_short_arn(identity.arn)}) in {target.region}"
    return Check("aws-identity", OK, detail), session, identity


def _check_aws_permissions(
    session: boto3.session.Session | None,
    identity: sts.Identity | None,
    region: str | None = None,
) -> Check:
    if session is None or identity is None:
        return Check(
            "aws-permissions",
            WARN,
            "skipped: no verified AWS identity",
            hint="Resolve the aws-identity warning first.",
        )
    return check_permissions(session, identity, region)


def check_permissions(
    session: boto3.session.Session, identity: sts.Identity, region: str | None = None
) -> Check:
    """Probe the ThingFlash permissions with read-only calls (no IAM simulation)."""
    if identity.arn.endswith(":root"):
        # The root warning itself is the aws-auth check's job.
        return Check("aws-permissions", OK, "account root user: every action is allowed")
    try:
        result = probe.run_probes(session)
    except AWSUnavailableError as exc:
        return Check("aws-permissions", WARN, exc.message, hint=exc.hint)

    if result.ok:
        return Check(
            "aws-permissions", OK, f"ThingFlash permissions verified ({result.total} checks)"
        )
    fix_url, fix_hint = _fix_link(identity, region or DEFAULT_REGION)
    if result.none_allowed:
        detail = "this identity has no ThingFlash permissions yet"
    else:
        preview = ", ".join(result.denied[:_MAX_DENIED_SHOWN])
        detail = f"{len(result.denied)} of {result.total} checks denied: {preview}"
    return Check("aws-permissions", FAIL, detail, hint=fix_hint, fixable=True, url=fix_url)


def can_write_iam(session: boto3.session.Session, identity: sts.Identity) -> bool:
    """Best-effort: may this identity attach the ThingFlash policy to itself?

    Asks IAM's policy simulator when the identity may use it (admins can); any doubt
    means False, and the caller falls back to the CloudFormation link.
    """
    principal = sts.parse_principal(identity.arn)
    if principal is None or principal.is_root:
        return False
    partition = identity.arn.split(":")[1]
    if principal.type == "user":
        source_arn = identity.arn
        attach = "iam:AttachUserPolicy"
    else:
        source_arn = f"arn:{partition}:iam::{identity.account}:role/{principal.name}"
        attach = "iam:AttachRolePolicy"
    try:
        results = iam.simulate(session, source_arn, ["iam:CreatePolicy", attach])
    except (SimulateNotAllowedError, AWSUnavailableError, ClientError, BotoCoreError):
        return False
    return bool(results) and all(results.values())


def _fix_link(identity: sts.Identity, region: str) -> tuple[str | None, str]:
    principal = sts.parse_principal(identity.arn)
    if principal is None or principal.is_root:
        return None, ("Attach the policy from `thingflash permissions` to this identity manually.")
    if principal.type == "role" and principal.name.startswith(_SSO_ROLE_PREFIX):
        return None, (
            "This is an IAM Identity Center (SSO) role. Ask an administrator to add the "
            "policy from `thingflash permissions` to your permission set."
        )
    if not bootstrap.hosted_template_matches():
        # No verified hosted template: never hand out a link to an unchecked file.
        return None, (
            "As an AWS admin: save the template with "
            "`thingflash permissions --template > thingflash-bootstrap.yaml`, open "
            f"{bootstrap.create_stack_url(region)} → Upload a template file, and set "
            f"PrincipalType={principal.type}, PrincipalName={principal.name}. "
            "Or run `thingflash doctor --fix` if this identity can write IAM."
        )
    return bootstrap.quick_create_url(region, principal), (
        "Open the link below as an AWS admin to attach the policy, "
        "or run `thingflash doctor --fix` if this identity can write IAM."
    )


def _short_arn(arn: str) -> str:
    return arn.rsplit(":", 1)[-1]
