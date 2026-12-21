from __future__ import annotations

import pytest
from botocore.exceptions import ClientError, LoginRefreshRequired, UnauthorizedSSOTokenError

from thingflash.aws import iot, probe, sts
from thingflash.aws.session import (
    SESSION_EXPIRED_MESSAGE,
    AWSSessionExpiredError,
    AWSUnavailableError,
    is_session_expired,
)
from thingflash.cli import main
from thingflash.core import doctor


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


@pytest.mark.parametrize(
    "exc",
    [
        _client_error("ExpiredToken"),
        _client_error("ExpiredTokenException"),
        _client_error("InvalidClientTokenId"),
        LoginRefreshRequired(),
        UnauthorizedSSOTokenError(),
        AWSSessionExpiredError(),
    ],
)
def test_expired_errors_are_recognised(exc: Exception) -> None:
    assert is_session_expired(exc)


def test_expired_error_is_found_through_wrapping() -> None:
    try:
        with iot.aws_errors("CreateThing"):
            raise _client_error("ExpiredTokenException")
    except iot.IoTError as wrapped:
        assert is_session_expired(wrapped)


@pytest.mark.parametrize("code", ["AccessDenied", "ThrottlingException"])
def test_other_errors_are_not_expiry(code: str) -> None:
    assert not is_session_expired(_client_error(code))


def _raise_in_app(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    def app() -> None:
        raise exc

    monkeypatch.setattr(main, "app", app)


def test_entrypoint_prints_one_line_for_expired_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    try:
        with iot.aws_errors("DescribeEndpoint"):
            raise _client_error("ExpiredTokenException")
    except iot.IoTError as wrapped:
        _raise_in_app(monkeypatch, wrapped)
    with pytest.raises(SystemExit) as info:
        main.entrypoint()
    assert info.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == SESSION_EXPIRED_MESSAGE + "\n"
    assert captured.out == ""
    assert SESSION_EXPIRED_MESSAGE == "AWS session expired — run `thingflash login`."


def test_entrypoint_turns_raw_sdk_errors_into_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _raise_in_app(monkeypatch, LoginRefreshRequired())
    with pytest.raises(SystemExit):
        main.entrypoint()
    assert capsys.readouterr().err.strip() == SESSION_EXPIRED_MESSAGE


def test_entrypoint_still_raises_real_bugs(monkeypatch: pytest.MonkeyPatch) -> None:
    _raise_in_app(monkeypatch, ZeroDivisionError())
    with pytest.raises(ZeroDivisionError):
        main.entrypoint()


class _Sts:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def get_caller_identity(self) -> dict[str, str]:
        raise self._exc


def test_sts_separates_expired_from_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sts, "make_client", lambda *_a, **_k: _Sts(_client_error("ExpiredToken")))
    with pytest.raises(AWSSessionExpiredError):
        sts.get_caller_identity(object())  # type: ignore[arg-type]

    rejected = _Sts(_client_error("InvalidClientTokenId"))
    monkeypatch.setattr(sts, "make_client", lambda *_a, **_k: rejected)
    with pytest.raises(AWSUnavailableError) as info:
        sts.get_caller_identity(object())  # type: ignore[arg-type]
    assert info.value.code == sts.REJECTED

    monkeypatch.setattr(sts, "make_client", lambda *_a, **_k: _Sts(LoginRefreshRequired()))
    with pytest.raises(AWSSessionExpiredError):
        sts.get_caller_identity(object())  # type: ignore[arg-type]


def test_probes_raise_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Expired:
        def __getattr__(self, _name: str) -> object:
            def call(**_k: object) -> None:
                raise _client_error("ExpiredTokenException")

            return call

    monkeypatch.setattr(probe, "make_client", lambda *_a, **_k: _Expired())
    with pytest.raises(AWSSessionExpiredError):
        probe.run_probes(object())  # type: ignore[arg-type]


def test_doctor_shows_expired_session_as_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    def expired(_session: object) -> sts.Identity:
        raise AWSSessionExpiredError()

    monkeypatch.setattr(doctor.sts, "get_caller_identity", expired)
    monkeypatch.setattr(doctor, "build_session", lambda **_k: object())
    identity = doctor.check_aws(profile="dev", region="us-east-1")[0]
    assert identity.status == doctor.WARN
    assert identity.detail == SESSION_EXPIRED_MESSAGE
