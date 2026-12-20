from collections.abc import Callable

import pytest

from thingflash.core.manifest import Manifest

ManifestFactory = Callable[..., Manifest]


@pytest.fixture
def make_manifest() -> ManifestFactory:
    def _make(
        *,
        name: str = "proj",
        prefix: str | None = "tf-proj-abc123",
        region: str = "us-east-1",
        thing_type: str = "sensor",
        groups: list[str] | None = None,
        mode: str = "least-privilege",
        topics: dict[str, str] | None = None,
        subscribe: list[str] | None = None,
    ) -> Manifest:
        mqtt: dict[str, object] = {"topics": topics or {}}
        if subscribe is not None:
            mqtt["subscribe"] = subscribe
        return Manifest(
            apiVersion="thingflash.com/v1",
            kind="IoTProject",
            metadata={"name": name, "prefix": prefix},
            aws={"region": region},
            fleet={
                "thingType": thing_type,
                "groups": groups or ["default"],
                "policies": {"mode": mode},
            },
            mqtt=mqtt,
        )

    return _make


@pytest.fixture(autouse=True)
def _hosted_template_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    """Doctor tests never fetch the hosted template over the network."""
    from thingflash.aws import bootstrap

    monkeypatch.setattr(bootstrap, "hosted_template_matches", lambda url=None: True)
