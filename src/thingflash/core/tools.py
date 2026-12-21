from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field

from thingflash.core import awscli
from thingflash.core.checks import Check
from thingflash.core.constants import FAIL, OK, WARN

MIN_PYTHON = (3, 11)
_VERSION_TIMEOUT_S = 10


@dataclass(frozen=True)
class Tool:
    name: str
    executable: str
    purpose: str
    version_args: tuple[str, ...] = ("--version",)
    brew_formula: str | None = None
    install: dict[str, str] = field(default_factory=dict)  # platform key -> shell command


AWS_CLI = Tool(
    name="aws-cli",
    executable="aws",
    purpose="AWS CLI v2: `aws login` sign-in",
    brew_formula="awscli",
    install={
        "darwin": 'curl "https://awscli.amazonaws.com/AWSCLIV2.pkg" -o AWSCLIV2.pkg'
        " && sudo installer -pkg AWSCLIV2.pkg -target /",
        # Per-user install: no sudo needed.
        "linux": 'curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip"'
        " -o awscliv2.zip && unzip -q awscliv2.zip"
        " && ./aws/install -i ~/.local/aws-cli -b ~/.local/bin --update",
        "win32": "msiexec.exe /i https://awscli.amazonaws.com/AWSCLIV2.msi",
    },
)

GIT = Tool(
    name="git",
    executable="git",
    purpose="keeps thingflash.yaml under version control",
    brew_formula="git",
    install={
        "darwin": "xcode-select --install",
        "linux": "sudo apt-get install -y git   # or: sudo dnf install -y git",
        "win32": "winget install --id Git.Git -e",
    },
)

TOOLS: tuple[Tool, ...] = (AWS_CLI, GIT)
TOOLS_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in TOOLS}


def check_tools() -> list[Check]:
    return [check_python(), *(check_tool(tool) for tool in TOOLS)]


def check_python() -> Check:
    info = sys.version_info
    version = f"{info.major}.{info.minor}.{info.micro}"
    if (info.major, info.minor) < MIN_PYTHON:
        need = ".".join(map(str, MIN_PYTHON))
        return Check("python", FAIL, f"Python {version}", hint=f"ThingFlash needs Python {need}+.")
    return Check("python", OK, f"Python {version}")


def check_tool(tool: Tool) -> Check:
    if tool is AWS_CLI:
        return check_aws_cli()
    path = shutil.which(tool.executable)
    if path is None:
        return Check(
            tool.name,
            WARN,
            f"not installed ({tool.purpose})",
            hint=f"Install: {install_hint(tool)}",
            fixable=True,
        )
    version = _read_version(path, tool.version_args)
    return Check(tool.name, OK, version or path)


def check_aws_cli() -> Check:
    tool = AWS_CLI
    cli = awscli.find()
    if cli is None:
        return Check(
            tool.name,
            WARN,
            f"not installed ({tool.purpose})",
            hint=f"Install: {install_hint(tool)}",
            fixable=True,
        )
    if cli.version is None:
        return Check(tool.name, WARN, f"{cli.path} (could not read its version)")
    if cli.version < (2, 0, 0):
        return Check(
            tool.name,
            WARN,
            f"aws-cli/{cli.version_str} (v1 is end-of-life)",
            hint=f"Upgrade to AWS CLI v2: {install_hint(tool)}",
            fixable=True,
        )
    need = ".".join(map(str, awscli.MIN_LOGIN_VERSION))
    if not cli.supports_login:
        return Check(
            tool.name,
            WARN,
            f"aws-cli/{cli.version_str} is too old for `aws login` (needs {need}+)",
            hint=f"Upgrade: {install_hint(tool)}",
            fixable=True,
        )
    if not cli.on_path:
        return Check(
            tool.name,
            OK,
            f"aws-cli/{cli.version_str} at {cli.path}",
            hint=f"Add {awscli.user_bin_dir()} to PATH to run `aws` yourself.",
        )
    return Check(tool.name, OK, f"aws-cli/{cli.version_str}")


def install_hint(tool: Tool) -> str:
    brew = brew_install_command(tool)
    if brew:
        return " ".join(brew)
    return tool.install.get(_platform_key(), tool.install.get("linux", ""))


def brew_install_command(tool: Tool) -> list[str] | None:
    if tool.brew_formula and _platform_key() == "darwin" and shutil.which("brew"):
        return ["brew", "install", tool.brew_formula]
    return None


def _platform_key() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _read_version(path: str, args: tuple[str, ...]) -> str | None:
    try:
        proc = subprocess.run(
            [path, *args],
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (proc.stdout or proc.stderr).strip()
    if not text:
        return None
    first = text.splitlines()[0]
    # `aws --version` prints "aws-cli/2.15.0 Python/3.11 ..." — keep the first token.
    match = re.match(r"(aws-cli/\S+)", first)
    return match.group(1) if match else first
