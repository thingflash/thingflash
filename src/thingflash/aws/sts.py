from __future__ import annotations

from dataclasses import dataclass

import boto3
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
)

from thingflash.aws.session import (
    AWSSessionExpiredError,
    AWSUnavailableError,
    is_session_expired,
    make_client,
)

NO_CREDENTIALS = "AWS_NO_CREDENTIALS"
REJECTED = "AWS_CREDENTIALS_REJECTED"

_AUTH_ERROR_CODES = {
    "InvalidClientTokenId",
    "AccessDenied",
    "SignatureDoesNotMatch",
    "AuthFailure",
    "UnrecognizedClientException",
}


@dataclass
class Identity:
    account: str
    arn: str
    user_id: str


ROOT = "root"


@dataclass
class Principal:
    type: str  # "user" | "role" | "root"
    name: str

    @property
    def is_root(self) -> bool:
        return self.type == ROOT


def parse_principal(arn: str) -> Principal | None:
    """Caller ARN -> the IAM user/role to attach policies to (PrincipalType/Name).

    arn:aws:iam::1:user/path/alice               -> user alice
    arn:aws:sts::1:assumed-role/DeployRole/sess  -> role DeployRole
    arn:aws:iam::1:root                          -> root
    Anything else (federated users, malformed ARNs) -> None.
    """
    parts = arn.split(":", 5)
    if len(parts) != 6 or parts[0] != "arn":
        return None
    resource = parts[5]
    if resource == ROOT:
        return Principal(ROOT, ROOT)
    if resource.startswith("user/"):
        return Principal("user", resource.split("/")[-1])
    if resource.startswith("assumed-role/"):
        parts = resource.split("/")
        if len(parts) >= 2:
            return Principal("role", parts[1])
    if resource.startswith("role/"):
        return Principal("role", resource.split("/")[-1])
    return None


def get_caller_identity(session: boto3.session.Session) -> Identity:
    client = make_client("sts", session=session)
    try:
        resp = client.get_caller_identity()
    except NoCredentialsError as exc:
        raise AWSUnavailableError(
            "No AWS credentials found.",
            code=NO_CREDENTIALS,
            hint="Run `thingflash login` (or set AWS_PROFILE / AWS_ACCESS_KEY_ID).",
        ) from exc
    except EndpointConnectionError as exc:
        raise AWSUnavailableError(
            "Could not reach AWS (offline?).",
            hint="Check your network connection and try again.",
        ) from exc
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"ExpiredToken", "ExpiredTokenException"}:
            raise AWSSessionExpiredError() from exc
        if code in _AUTH_ERROR_CODES:
            raise AWSUnavailableError(
                f"AWS rejected the credentials ({code}).",
                code=REJECTED,
                hint="Run `thingflash login` to sign in again.",
            ) from exc
        raise
    except BotoCoreError as exc:
        if is_session_expired(exc):
            raise AWSSessionExpiredError() from exc
        raise AWSUnavailableError(f"Could not load AWS credentials: {exc}") from exc
    return Identity(
        account=resp["Account"],
        arn=resp["Arn"],
        user_id=resp["UserId"],
    )
