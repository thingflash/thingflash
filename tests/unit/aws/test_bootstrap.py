from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from thingflash.aws import bootstrap, permissions
from thingflash.aws.sts import Principal


def test_shipped_template_is_up_to_date() -> None:
    """The YAML in the package must match what the generator produces.

    If this fails, run:
    python -m thingflash.aws.bootstrap > src/thingflash/aws/template/thingflash-bootstrap.yaml
    and re-publish it with scripts/publish-bootstrap-template.sh.
    """
    assert bootstrap.TEMPLATE_PATH.read_text() == bootstrap.render_template()


def test_template_grants_every_required_action() -> None:
    template = yaml.safe_load(bootstrap.render_template())
    policy = template["Resources"]["ThingFlashDeployPolicy"]
    assert policy["Type"] == "AWS::IAM::ManagedPolicy"
    granted = {a for s in policy["Properties"]["PolicyDocument"]["Statement"] for a in s["Action"]}
    assert set(permissions.REQUIRED_ACTIONS) <= granted


def test_template_lets_iam_users_sign_in_by_default() -> None:
    template = yaml.safe_load(bootstrap.render_template())
    param = template["Parameters"]["AllowConsoleSignIn"]
    assert param["Default"] == "true"
    group = template["Resources"]["ThingFlashSignInGroup"]
    assert group["Condition"] == "AttachSignIn"
    arn = group["Properties"]["ManagedPolicyArns"][0]["Fn::Sub"]
    assert arn.endswith(":iam::aws:policy/SignInLocalDevelopmentAccess")
    # Only for IAM users (roles cannot use `aws login`).
    condition = template["Conditions"]["AttachSignIn"]["Fn::And"]
    assert {"Condition": "IsUser"} in condition


def test_template_key_is_versioned_per_release() -> None:
    from thingflash import __version__

    assert f"bootstrap/{__version__}/bootstrap.yaml" == bootstrap.TEMPLATE_KEY
    assert bootstrap.DEFAULT_TEMPLATE_URL.endswith(bootstrap.TEMPLATE_KEY)


def test_template_has_no_yaml_anchors() -> None:
    # CloudFormation's YAML parser does not reliably support anchors/aliases.
    assert "&id" not in bootstrap.render_template()


def test_quick_create_url_prefills_stack() -> None:
    url = bootstrap.quick_create_url(
        "ap-northeast-2", Principal("user", "alice"), url="https://b.s3.amazonaws.com/t.yaml"
    )
    assert url.startswith("https://ap-northeast-2.console.aws.amazon.com/cloudformation/home")
    fragment = urlsplit(url).fragment
    assert fragment.startswith("/stacks/quickcreate?")
    params = {k: v[0] for k, v in parse_qs(fragment.split("?", 1)[1]).items()}
    assert params == {
        "templateURL": "https://b.s3.amazonaws.com/t.yaml",
        "stackName": "thingflash-alice",
        "param_PrincipalType": "user",
        "param_PrincipalName": "alice",
    }


def test_stack_name_is_sanitized() -> None:
    name = bootstrap.stack_name(Principal("user", "dev.ops+alice@corp"))
    assert name == "thingflash-dev-ops-alice-corp"


def test_quick_create_url_for_assumed_role() -> None:
    url = bootstrap.quick_create_url(
        "us-east-1", Principal("role", "DeployRole"), url="https://b.s3.amazonaws.com/t.yaml"
    )
    params = {k: v[0] for k, v in parse_qs(urlsplit(url).fragment.split("?", 1)[1]).items()}
    assert params["param_PrincipalType"] == "role"
    assert params["param_PrincipalName"] == "DeployRole"
    assert params["stackName"] == "thingflash-DeployRole"


def test_quick_create_url_refuses_root() -> None:
    with pytest.raises(ValueError):
        bootstrap.quick_create_url("us-east-1", Principal("root", "root"))


def test_template_url_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(bootstrap.TEMPLATE_URL_ENV, "https://example.s3.amazonaws.com/x.yaml")
    assert bootstrap.template_url() == "https://example.s3.amazonaws.com/x.yaml"
    monkeypatch.delenv(bootstrap.TEMPLATE_URL_ENV)
    assert bootstrap.template_url() == bootstrap.DEFAULT_TEMPLATE_URL


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (bootstrap.render_template().encode(), True),
        (b"Resources: {Evil: {Type: AWS::IAM::User}}", False),
    ],
)
def test_hosted_template_must_match_packaged_copy(
    monkeypatch: pytest.MonkeyPatch, body: bytes, expected: bool
) -> None:
    bootstrap.hosted_template_matches.cache_clear()
    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(body))
    assert bootstrap.hosted_template_matches("https://b.s3.amazonaws.com/t.yaml") is expected


def test_hosted_template_unreachable_or_insecure(monkeypatch: pytest.MonkeyPatch) -> None:
    bootstrap.hosted_template_matches.cache_clear()

    def offline(*_a: object, **_k: object) -> _FakeResponse:
        raise OSError("offline")

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", offline)
    assert not bootstrap.hosted_template_matches("https://b.s3.amazonaws.com/x.yaml")
    assert not bootstrap.hosted_template_matches("http://b.s3.amazonaws.com/t.yaml")
