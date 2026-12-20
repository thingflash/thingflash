import itertools
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from moto import mock_aws
from moto.iot import models as moto_iot

_clock = itertools.count()


@pytest.fixture
def moto_aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A fake AWS account (moto): nothing here ever reaches real AWS.

    Real AWS GetPolicy returns ``creationDate``, which ThingFlash uses to prove it
    created a policy; moto omits it, so it is added here (unique per policy object).
    """
    for var in ("AWS_PROFILE",):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent/credentials")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/config")

    original_init = moto_iot.FakePolicy.__init__
    original_get = moto_iot.FakePolicy.to_get_dict

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        self.tf_created = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=next(_clock))

    def to_get_dict(self: Any) -> dict[str, Any]:
        return {**original_get(self), "creationDate": self.tf_created.timestamp()}

    monkeypatch.setattr(moto_iot.FakePolicy, "__init__", init)
    monkeypatch.setattr(moto_iot.FakePolicy, "to_get_dict", to_get_dict)
    with mock_aws():
        yield
