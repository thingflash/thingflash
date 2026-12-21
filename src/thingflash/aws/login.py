"""Run `aws login` (console credentials -> short-lived, auto-refreshing CLI session)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import IO, Any

SIGNIN_POLICY = "SignInLocalDevelopmentAccess"
SIGNIN_POLICY_ARN = f"arn:aws:iam::aws:policy/{SIGNIN_POLICY}"

_MISSING_PERMISSION = re.compile(
    r"INSUFFICIENT_PERMISSIONS|SignInLocalDevelopmentAccess|signin:(AuthorizeOAuth2Access|"
    r"CreateOAuth2Token)|insufficient permissions",
    re.IGNORECASE,
)
_PROFILE_HAS_KEYS = re.compile(r"already configured with Access Key credentials", re.IGNORECASE)
_STDERR_KEEP = 64 * 1024


def needs_remote(env: Mapping[str, str] | None = None, platform: str | None = None) -> bool:
    """True when this machine cannot open a browser for the sign-in page."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return True
    if platform.startswith("linux"):
        return not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
    return False


def login_command(
    cli: str, profile: str, region: str, *, remote: bool, sso: bool = False
) -> list[str]:
    if sso:
        command = [cli, "sso", "login", "--profile", profile]
        return [*command, "--use-device-code"] if remote else command
    command = [cli, "login", "--profile", profile, "--region", region]
    return [*command, "--remote"] if remote else command


@dataclass(frozen=True)
class LoginResult:
    exit_code: int
    missing_permission: bool = False
    interrupted: bool = False
    profile_has_keys: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.interrupted


Popen = Callable[..., Any]


def run(command: list[str], *, popen: Popen = subprocess.Popen) -> LoginResult:
    """Run the AWS CLI interactively; stdin/stdout are the user's terminal.

    stderr is passed through live and also scanned so we can explain a missing
    SignInLocalDevelopmentAccess policy. Nothing from it is logged or stored.
    """
    proc = popen(command, stderr=subprocess.PIPE)
    captured: list[bytes] = []
    pump = threading.Thread(target=_tee, args=(proc.stderr, captured), daemon=True)
    pump.start()
    interrupted = False
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        interrupted = True
        proc.terminate()
        code = proc.wait()
    pump.join(timeout=2)
    text = b"".join(captured).decode("utf-8", "replace")
    return LoginResult(
        exit_code=int(code),
        missing_permission=code != 0 and bool(_MISSING_PERMISSION.search(text)),
        interrupted=interrupted,
        profile_has_keys=code != 0 and bool(_PROFILE_HAS_KEYS.search(text)),
    )


def _tee(stream: IO[bytes] | None, captured: list[bytes]) -> None:
    if stream is None:
        return
    size = 0
    out = getattr(sys.stderr, "buffer", None)
    while chunk := stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096):
        if out is not None:
            out.write(chunk)
            out.flush()
        else:
            sys.stderr.write(chunk.decode("utf-8", "replace"))
        if size < _STDERR_KEEP:
            captured.append(chunk)
            size += len(chunk)
