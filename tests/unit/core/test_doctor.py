from pathlib import Path

import pytest

from thingflash.aws.probe import ProbeResult
from thingflash.aws.session import (
    AWSConfigError,
    AWSUnavailableError,
    IamWriteNotAllowedError,
    SimulateNotAllowedError,
)
from thingflash.aws.sts import Identity, Principal
from thingflash.core import doctor, scaffold
from thingflash.core.scaffold import ProjectConfig

_ARN = "arn:aws:iam::123456789012:user/alice"


def _init(root: Path) -> None:
    scaffold.init_project(ProjectConfig(name="proj", region="us-east-1"), root=root)


def _fake_identity(_session: object) -> Identity:
    return Identity(account="123456789012", arn=_ARN, user_id="AIDAEXAMPLE")


_ALL = ["iot:DescribeEndpoint", "iot:ListTopicRules", "iam:GetRole"]


def _probes(monkeypatch: pytest.MonkeyPatch, *, denied: list[str] | None = None) -> None:
    denied = denied or []
    result = ProbeResult(allowed=[a for a in _ALL if a not in denied], denied=denied)
    monkeypatch.setattr(doctor.probe, "run_probes", lambda _session: result)


def test_doctor_flags_missing_manifest(tmp_path: Path) -> None:
    checks = {c.name: c for c in doctor.run_checks(tmp_path, skip_aws=True)}
    assert checks["manifest"].status == doctor.FAIL
    assert doctor.has_failures(doctor.run_checks(tmp_path, skip_aws=True))


def test_doctor_local_only_passes(tmp_path: Path) -> None:
    _init(tmp_path)
    checks = {c.name: c.status for c in doctor.run_checks(tmp_path, skip_aws=True)}
    assert checks["manifest"] == doctor.OK
    assert checks["state"] == doctor.OK
    assert checks["aws"] == doctor.WARN  # skipped
    assert not doctor.has_failures(doctor.run_checks(tmp_path, skip_aws=True))


def test_doctor_aws_all_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path)
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)
    _probes(monkeypatch)
    checks = {c.name: c for c in doctor.run_checks(tmp_path)}
    assert checks["aws-identity"].status == doctor.OK
    assert "123456789012" in checks["aws-identity"].detail
    assert checks["aws-permissions"].status == doctor.OK
    assert not doctor.has_failures(list(checks.values()))


def test_doctor_aws_denied_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path)
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)

    _probes(monkeypatch, denied=["iam:GetRole"])
    checks = {c.name: c for c in doctor.run_checks(tmp_path)}
    assert checks["aws-permissions"].status == doctor.FAIL
    assert "iam:GetRole" in checks["aws-permissions"].detail
    assert "1 of 3" in checks["aws-permissions"].detail
    assert doctor.has_failures(list(checks.values()))


def test_doctor_permission_check_does_not_need_simulation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)

    def no_simulate(*_a: object, **_k: object) -> dict[str, bool]:
        raise SimulateNotAllowedError("denied")

    monkeypatch.setattr(doctor.iam, "simulate", no_simulate)
    _probes(monkeypatch)
    checks = {c.name: c for c in doctor.run_checks(tmp_path)}
    assert checks["aws-permissions"].status == doctor.OK


def test_doctor_probe_error_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path)
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)

    def flaky(_session: object) -> ProbeResult:
        raise AWSUnavailableError("Could not check iot:DescribeEndpoint", hint="retry")

    monkeypatch.setattr(doctor.probe, "run_probes", flaky)
    checks = {c.name: c for c in doctor.run_checks(tmp_path)}
    assert checks["aws-permissions"].status == doctor.WARN
    assert not doctor.has_failures(list(checks.values()))


def test_doctor_offline_warns_not_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path)

    def raise_unavailable(_session: object) -> Identity:
        raise AWSUnavailableError("offline", hint="check network")

    monkeypatch.setattr(doctor.sts, "get_caller_identity", raise_unavailable)
    checks = {c.name: c for c in doctor.run_checks(tmp_path)}
    assert checks["aws-identity"].status == doctor.WARN
    assert checks["aws-permissions"].status == doctor.WARN
    assert not doctor.has_failures(list(checks.values()))


def test_permissions_denied_detects_failed_check() -> None:
    denied = [doctor.Check("aws-permissions", doctor.FAIL, "2 denied")]
    allowed = [doctor.Check("aws-permissions", doctor.OK, "all allowed")]
    assert doctor.permissions_denied(denied)
    assert not doctor.permissions_denied(allowed)


def _patch_fix_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Stub session/identity so fix_permissions never touches real AWS."""
    monkeypatch.setattr(doctor, "build_session", lambda **k: object())
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)
    calls: dict[str, object] = {}

    def fake_ensure(session: object, name: str, doc: object, *, account: str) -> str:
        calls["ensure"] = (name, account)
        return f"arn:aws:iam::{account}:policy/{name}"

    def fake_attach(session: object, principal: Principal, policy_arn: str) -> None:
        calls["attach"] = (principal.type, principal.name, policy_arn)

    monkeypatch.setattr(doctor.iam, "ensure_policy", fake_ensure)
    monkeypatch.setattr(doctor.iam, "attach_policy", fake_attach)
    return calls


def test_fix_permissions_creates_and_attaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    calls = _patch_fix_env(monkeypatch)
    result = doctor.fix_permissions(tmp_path)
    assert result.principal_type == "user"
    assert result.principal_name == "alice"
    assert result.policy_name == doctor.permissions.POLICY_NAME
    assert result.policy_arn.endswith(doctor.permissions.POLICY_NAME)
    assert calls["attach"] == ("user", "alice", result.policy_arn)


def test_fix_permissions_unsupported_identity_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    _patch_fix_env(monkeypatch)

    def root_identity(_session: object) -> Identity:
        return Identity(account="123456789012", arn="arn:aws:iam::123456789012:root", user_id="X")

    monkeypatch.setattr(doctor.sts, "get_caller_identity", root_identity)
    with pytest.raises(AWSConfigError):
        doctor.fix_permissions(tmp_path)


def test_fix_permissions_propagates_write_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    _patch_fix_env(monkeypatch)

    def deny(*_a: object, **_k: object) -> str:
        raise IamWriteNotAllowedError("denied", hint="ask an admin")

    monkeypatch.setattr(doctor.iam, "ensure_policy", deny)
    with pytest.raises(IamWriteNotAllowedError):
        doctor.fix_permissions(tmp_path)


def _identity_with(arn: str) -> object:
    def fake(_session: object) -> Identity:
        return Identity(account="123456789012", arn=arn, user_id="X")

    return fake


def test_denied_permissions_carry_quick_create_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)
    _probes(monkeypatch, denied=_ALL)
    perm = doctor.find(doctor.run_checks(tmp_path), "aws-permissions")
    assert perm is not None and perm.status == doctor.FAIL
    assert "no ThingFlash permissions yet" in perm.detail
    assert perm.fixable
    assert perm.url is not None
    assert "us-east-1.console.aws.amazon.com/cloudformation" in perm.url
    assert "param_PrincipalName=alice" in perm.url


def test_root_identity_warns_without_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path)
    monkeypatch.setattr(
        doctor.sts, "get_caller_identity", _identity_with("arn:aws:iam::123456789012:root")
    )
    checks = doctor.run_checks(tmp_path)
    perm = doctor.find(checks, "aws-permissions")
    assert perm is not None and perm.status == doctor.OK
    assert not perm.fixable and perm.url is None
    auth_check = doctor.find(checks, "aws-auth")
    assert auth_check is not None and auth_check.status == doctor.WARN
    assert "root" in auth_check.detail


def test_sso_role_gets_hint_instead_of_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    arn = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Dev_abc123/alice"
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _identity_with(arn))
    _probes(monkeypatch, denied=_ALL)
    perm = doctor.find(doctor.run_checks(tmp_path), "aws-permissions")
    assert perm is not None and perm.url is None
    assert perm.hint is not None and "permission set" in perm.hint


def test_run_checks_includes_tool_checks(tmp_path: Path) -> None:
    names = {c.name for c in doctor.run_checks(tmp_path, skip_aws=True)}
    assert {"python", "aws-cli", "git"} <= names


def test_unverified_hosted_template_gives_upload_steps_not_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path)
    monkeypatch.setattr(doctor.sts, "get_caller_identity", _fake_identity)
    _probes(monkeypatch, denied=_ALL)
    monkeypatch.setattr(doctor.bootstrap, "hosted_template_matches", lambda url=None: False)
    perm = doctor.find(doctor.run_checks(tmp_path), "aws-permissions")
    assert perm is not None and perm.fixable
    assert perm.url is None
    assert perm.hint is not None
    assert "permissions --template" in perm.hint
    assert "PrincipalName=alice" in perm.hint


@pytest.mark.parametrize(
    ("arn", "source", "attach"),
    [
        (_ARN, _ARN, "iam:AttachUserPolicy"),
        (
            "arn:aws:sts::123456789012:assumed-role/DevRole/alice",
            "arn:aws:iam::123456789012:role/DevRole",
            "iam:AttachRolePolicy",
        ),
    ],
)
def test_can_write_iam_simulates_the_right_principal(
    monkeypatch: pytest.MonkeyPatch, arn: str, source: str, attach: str
) -> None:
    seen: list[tuple[str, list[str]]] = []

    def fake_simulate(_s: object, src: str, actions: list[str], **_k: object) -> dict[str, bool]:
        seen.append((src, actions))
        return {a: True for a in actions}

    monkeypatch.setattr(doctor.iam, "simulate", fake_simulate)
    identity = Identity(account="123456789012", arn=arn, user_id="X")
    assert doctor.can_write_iam(object(), identity)  # type: ignore[arg-type]
    assert seen == [(source, ["iam:CreatePolicy", attach])]


def test_can_write_iam_is_false_when_unsure(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_a: object, **_k: object) -> dict[str, bool]:
        raise SimulateNotAllowedError("denied")

    monkeypatch.setattr(doctor.iam, "simulate", denied)
    identity = Identity(account="123456789012", arn=_ARN, user_id="X")
    assert not doctor.can_write_iam(object(), identity)  # type: ignore[arg-type]
    root = Identity(account="123456789012", arn="arn:aws:iam::123456789012:root", user_id="X")
    assert not doctor.can_write_iam(object(), root)  # type: ignore[arg-type]


class _Creds:
    def __init__(self, method: str, key: str) -> None:
        self.method = method
        self._key = key

    def get_frozen_credentials(self) -> object:
        return type("Frozen", (), {"access_key": self._key})()


class _Session:
    def __init__(self, method: str, key: str) -> None:
        self._creds = _Creds(method, key)

    def get_credentials(self) -> _Creds:
        return self._creds


@pytest.mark.parametrize(
    ("method", "key", "status", "text"),
    [
        ("login", "ASIAABCDEFGHIJKLMNOP", doctor.OK, "login session, refreshes automatically"),
        ("login-via-aws-cli", "ASIAABCDEFGHIJKLMNOP", doctor.OK, "login session"),
        ("sso", "ASIAABCDEFGHIJKLMNOP", doctor.OK, "SSO"),
        ("iam-role", "ASIAABCDEFGHIJKLMNOP", doctor.OK, "instance role"),
        ("env", "ASIAABCDEFGHIJKLMNOP", doctor.OK, "environment variables"),
        ("shared-credentials-file", "AKIAABCDEFGHIJKLMNOP", doctor.WARN, "long-lived access keys"),
        ("env", "AKIAABCDEFGHIJKLMNOP", doctor.WARN, "long-lived access keys"),
    ],
)
def test_auth_check_shows_method_and_region(method: str, key: str, status: str, text: str) -> None:
    identity = Identity(account="123456789012", arn=_ARN, user_id="X")
    check = doctor.check_auth(_Session(method, key), identity, "ap-northeast-2")  # type: ignore[arg-type]
    assert check.status == status
    assert text in check.detail
    assert "ap-northeast-2" in check.detail
    if status == doctor.WARN:
        assert check.hint is not None and "thingflash login" in check.hint
