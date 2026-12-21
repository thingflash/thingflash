from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError

from thingflash.aws import probe
from thingflash.aws.session import AWSUnavailableError, build_session


def test_all_probes_pass_with_full_access(moto_aws: None) -> None:
    result = probe.run_probes(build_session(region="us-east-1"))
    assert result.ok
    assert result.denied == []
    assert result.total == len(probe.PROBES)


def _error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "nope"}}, "Op")


class _Client:
    def __init__(self, failures: dict[str, str]) -> None:
        self._failures = failures

    def __getattr__(self, name: str) -> Any:
        def call(**_kwargs: Any) -> dict[str, Any]:
            if name in self._failures:
                raise _error(self._failures[name])
            return {}

        return call


def _patch_clients(monkeypatch: pytest.MonkeyPatch, failures: dict[str, str]) -> None:
    monkeypatch.setattr(probe, "make_client", lambda _service, **_k: _Client(failures))


def test_access_denied_is_reported_per_action(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_clients(
        monkeypatch,
        {"describe_endpoint": "AccessDeniedException", "get_role": "AccessDenied"},
    )
    result = probe.run_probes(object())  # type: ignore[arg-type]
    assert not result.ok
    assert result.denied == ["iot:DescribeEndpoint", "iam:GetRole"]
    assert not result.none_allowed


def test_everything_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    every = {
        "describe_endpoint": "AccessDeniedException",
        "list_topic_rules": "AccessDeniedException",
        "describe_thing_type": "AccessDeniedException",
        "get_role": "AccessDenied",
        "describe_stacks": "AccessDenied",
    }
    _patch_clients(monkeypatch, every)
    result = probe.run_probes(object())  # type: ignore[arg-type]
    assert result.none_allowed and not result.ok


def test_not_found_counts_as_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_clients(
        monkeypatch,
        {
            "describe_thing_type": "ResourceNotFoundException",
            "get_role": "NoSuchEntity",
            "describe_stacks": "ValidationError",
        },
    )
    assert probe.run_probes(object()).ok  # type: ignore[arg-type]


def test_unexpected_error_is_not_a_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_clients(monkeypatch, {"describe_endpoint": "ThrottlingException"})
    with pytest.raises(AWSUnavailableError) as info:
        probe.run_probes(object())  # type: ignore[arg-type]
    assert isinstance(info.value.__cause__, ClientError)
