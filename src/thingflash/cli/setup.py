from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tempfile
import webbrowser
import zipfile
from collections.abc import Callable
from pathlib import Path

import typer

from thingflash.aws import auth, bootstrap, credentials, login, sts
from thingflash.aws.session import build_session
from thingflash.cli.common import OutputFormat
from thingflash.cli.output import console, render_doctor
from thingflash.core import awscli, tools
from thingflash.core.checks import Check
from thingflash.core.constants import OK
from thingflash.core.errors import ThingFlashError

_PROPAGATION_NOTE = "IAM changes can take 10-30 seconds to apply."


def is_interactive(*, yes: bool, out: OutputFormat) -> bool:
    return not yes and out == OutputFormat.table and sys.stdin.isatty()


def step(number: int, total: int, title: str) -> None:
    console.print(f"\n[bold cyan]Step {number}/{total}[/bold cyan]  [bold]{title}[/bold]")


# --- tools -----------------------------------------------------------------


def offer_tool_installs(checks: list[Check], *, interactive: bool) -> list[Check]:
    refreshed: list[Check] = []
    for check in checks:
        tool = tools.TOOLS_BY_NAME.get(check.name)
        if tool is None or check.status == OK or not check.fixable:
            refreshed.append(check)
            continue
        command = tools.brew_install_command(tool)
        if (
            interactive
            and command
            and typer.confirm(f"Install {tool.name} now with `{' '.join(command)}`?", default=True)
        ):
            subprocess.run(command, check=False)
            check = tools.check_tool(tool)
            style = "green" if check.status == OK else "yellow"
            console.print(f"  [{style}]{tool.name}: {check.detail}[/{style}]")
        elif check.hint:
            console.print(f"  [yellow]{tool.name}[/yellow]: {check.hint}")
        refreshed.append(check)
    return refreshed


# --- AWS CLI -----------------------------------------------------------------

_INSTALL_DOCS = "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"


def ensure_aws_cli(*, interactive: bool, require_login: bool = True) -> awscli.AwsCli | None:
    """Find an AWS CLI good enough for sign-in; offer (never force) to install one."""
    cli = awscli.find()
    if cli is not None and _good_enough(cli, require_login):
        where = "" if cli.on_path else f" at {cli.path}"
        console.print(f"  [green]✓[/green] AWS CLI {cli.version_str} found{where}")
        return cli

    need = ".".join(map(str, awscli.MIN_LOGIN_VERSION))
    if cli is not None:
        console.print(
            f"  [yellow]AWS CLI {cli.version_str} is too old for `aws login` (needs {need}+).[/]"
        )
    else:
        console.print(
            "  [yellow]AWS CLI not found.[/yellow] ThingFlash uses it to sign you in "
            "with `aws login` (no access keys)."
        )
    key = awscli.platform_key()
    if key == "linux":
        installed = _offer_linux_install(interactive=interactive)
    elif key == "darwin":
        installed = _offer_macos_install(interactive=interactive)
    else:
        console.print(f"  Install AWS CLI v2: {_INSTALL_DOCS}")
        installed = None
    if installed is not None and _good_enough(installed, require_login):
        return installed
    return cli


def _good_enough(cli: awscli.AwsCli, require_login: bool) -> bool:
    if require_login:
        return cli.supports_login
    return cli.version is not None and cli.version >= (2, 0, 0)


def _offer_linux_install(*, interactive: bool) -> awscli.AwsCli | None:
    workdir = Path(tempfile.mkdtemp(prefix="thingflash-awscli-"))
    try:
        plan = awscli.linux_install_plan(workdir)
        if plan is None:
            console.print(f"  No AWS CLI build for CPU '{platform.machine()}'. See {_INSTALL_DOCS}")
            return None
        console.print("  ThingFlash can install AWS CLI v2 for your user only (no sudo):")
        for line in plan.describe():
            console.print(f"    {line}", soft_wrap=True, markup=False, highlight=False)
        if not interactive or not typer.confirm("  Install it now?", default=True):
            return None
        try:
            with console.status("Downloading and installing AWS CLI v2…"):
                cli = awscli.install_linux(plan)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            console.print(f"  [red]Install failed: {exc}[/red]")
            return None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if cli is None:
        console.print("  [red]The AWS CLI installer failed (see the output above).[/red]")
        return None
    console.print(f"  [green]✓[/green] Installed AWS CLI {cli.version_str} to {cli.path}")
    if not cli.on_path:
        warn_bin_not_on_path()
    return cli


def warn_bin_not_on_path() -> None:
    bin_dir = awscli.user_bin_dir()
    console.print(
        f"  [yellow]{bin_dir} is not on your PATH.[/yellow] ThingFlash uses the full path, "
        "but to run `aws` yourself, log in again or run:"
    )
    console.print('    export PATH="$HOME/.local/bin:$PATH"', markup=False, highlight=False)


def _offer_macos_install(*, interactive: bool) -> awscli.AwsCli | None:
    suggestions = awscli.macos_suggestions()
    command = tools.brew_install_command(tools.AWS_CLI)
    if command is None or not interactive:
        console.print("  Install or upgrade it with one of:")
        for line in suggestions:
            console.print(f"    {line}", soft_wrap=True, markup=False, highlight=False)
        return None
    if not typer.confirm(f"  Install the latest AWS CLI now with `{' '.join(command)}`?"):
        return None
    subprocess.run(command, check=False)
    return awscli.find()


# --- sign-in -------------------------------------------------------------------


def sign_in(
    profile: str, region: str, *, cli: awscli.AwsCli, remote: bool | None = None
) -> sts.Identity | None:
    """Run `aws login` (or `aws sso login` for SSO profiles), then verify with STS."""
    sso = auth.profile_kind(profile) == "sso"
    remote = login.needs_remote() if remote is None else remote
    if remote:
        console.print(
            "  This server has no browser. Open this link on your phone or laptop, "
            "sign in, and paste the code back here:"
        )
    command = login.login_command(cli.path, profile, region, remote=remote, sso=sso)
    result = login.run(command)
    if result.interrupted:
        console.print("\n  [yellow]Sign-in cancelled.[/yellow]")
        return None
    if not result.ok:
        explain_login_failure(result)
        return None
    try:
        return verify_identity(profile, region)
    except ThingFlashError as exc:
        console.print(f"  [red]{exc.message}[/red]" + (f" {exc.hint}" if exc.hint else ""))
        return None


def explain_login_failure(result: login.LoginResult) -> None:
    if result.missing_permission:
        console.print(
            f"  [red]AWS refused the sign-in: this IAM user lacks the AWS managed policy "
            f"[bold]{login.SIGNIN_POLICY}[/bold].[/red]"
        )
    else:
        console.print(f"  [red]`aws login` did not finish (exit code {result.exit_code}).[/red]")
        console.print(
            f"  If you signed in as an IAM user, it needs the AWS managed policy "
            f"[bold]{login.SIGNIN_POLICY}[/bold]."
        )
    console.print(
        "  An administrator can attach it in the IAM console (Users → your user → "
        "Add permissions), or with:\n"
        f"    aws iam attach-user-policy --user-name <your-user> "
        f"--policy-arn {login.SIGNIN_POLICY_ARN}\n"
        "  The root user needs nothing extra. Then run [cyan]thingflash login[/cyan] again."
    )


def verify_identity(profile: str, region: str) -> sts.Identity:
    session = build_session(profile=profile, region=region)
    identity = sts.get_caller_identity(session)
    info = auth.describe(session)
    how = _how(info)
    console.print(
        f"  [green]✓[/green] Signed in as [bold]{_short_arn(identity.arn)}[/bold] in account "
        f"{identity.account} ({region}){how}"
    )
    keys_shadow_login = auth.profile_kind(profile) == "login"
    if info is not None and info.method == "shared-credentials-file" and keys_shadow_login:
        console.print(
            f"  [yellow]Profile '{profile}' also has access keys in "
            f"{credentials.credentials_file()}; AWS tools use those before your sign-in.[/] "
            "Remove them (or use another --profile) to stop using long-lived keys."
        )
    if identity.arn.endswith(":root"):
        warn_root()
    return identity


def _how(info: auth.AuthInfo | None) -> str:
    if info is None:
        return ""
    if info.is_login_session:
        return " — no access keys stored"
    if info.long_lived:
        return " — using long-lived access keys"
    return f" — {info.label}"


def warn_root() -> None:
    console.print(
        "  [bold red]Warning: this is the account root user.[/bold red] Root can do anything "
        "and cannot be restricted. Create an IAM user with administrator access for daily "
        "work and sign in with that instead. Continuing as root."
    )


def _short_arn(arn: str) -> str:
    return arn.split(":", 5)[-1]


# --- credentials -------------------------------------------------------------

_CHOICE_KEYS = "keys"
_CHOICE_SSO = "sso"
_CHOICE_SKIP = "skip"


def ensure_credentials(profile: str, region: str, *, interactive: bool) -> bool:
    if credentials.has_credentials(profile):
        console.print(f"  [green]✓[/green] AWS credentials found for profile [bold]{profile}[/]")
        return True

    console.print(f"  [yellow]No AWS credentials found for profile [bold]{profile}[/bold].[/]")
    console.print(
        "\n  To create an access key for your IAM user:\n"
        f"    1. Open [link={credentials.IAM_USERS_URL}]{credentials.IAM_USERS_URL}[/link]\n"
        "    2. Pick your user (or create one) → [bold]Security credentials[/bold]"
        " → [bold]Create access key[/bold]\n"
        "    3. Choose [bold]Command Line Interface (CLI)[/bold] and copy both keys.\n"
        "  [dim]Avoid using root user keys.[/dim]"
    )
    if not interactive:
        console.print(
            f"\n  Then run [cyan]aws configure --profile {profile}[/cyan] "
            "or re-run [cyan]thingflash init[/cyan] in a terminal."
        )
        return False

    choices = [_CHOICE_KEYS, _CHOICE_SKIP]
    if shutil.which("aws"):
        choices.insert(1, _CHOICE_SSO)
    sso = "   [bold]sso[/bold] = sign in with IAM Identity Center" if _CHOICE_SSO in choices else ""
    console.print(
        f"\n  [bold]keys[/bold] = paste an access key now{sso}   [bold]skip[/bold] = do it later"
    )
    choice = _prompt_choice("  How do you want to sign in?", choices, default=_CHOICE_KEYS)
    if choice == _CHOICE_SKIP:
        return False
    if choice == _CHOICE_SSO:
        subprocess.run(["aws", "configure", "sso", "--profile", profile], check=False)
        return credentials.has_credentials(profile)
    return prompt_access_keys(profile, region)


def _prompt_choice(question: str, choices: list[str], *, default: str) -> str:
    options = "/".join(choices)
    while True:
        answer = str(typer.prompt(f"{question} [{options}]", default=default)).strip().lower()
        if answer in choices:
            return answer
        console.print(f"  [red]Please type one of: {options}[/red]")


def prompt_access_keys(profile: str, region: str) -> bool:
    for _attempt in range(3):
        access_key = typer.prompt("  AWS Access Key ID")
        secret_key = typer.prompt("  AWS Secret Access Key", hide_input=True)
        try:
            saved = credentials.save_profile(profile, access_key, secret_key, region)
        except ThingFlashError as exc:
            console.print(f"  [red]{exc.message}[/red]" + (f" {exc.hint}" if exc.hint else ""))
            continue
        console.print(
            f"  [green]✓[/green] Saved profile [bold]{saved.profile}[/bold] to "
            f"{saved.credentials_file} and {saved.config_file}"
        )
        return True
    return False


# --- permissions -------------------------------------------------------------


def offer_permission_fix(
    check: Check,
    *,
    interactive: bool,
    recheck: Callable[[], list[Check]],
) -> Check:
    render_permission_help(check)
    if not interactive:
        return check

    if check.url:
        open_now = typer.confirm("Open this link in your browser now?", default=True)
        if open_now and not webbrowser.open(check.url):
            console.print("  [yellow]Could not open a browser. Copy the link above.[/yellow]")
    console.print(
        "\nIn the AWS console: tick [bold]I acknowledge that AWS CloudFormation might create "
        "IAM resources[/bold], click [bold]Create stack[/bold], and wait for "
        "[green]CREATE_COMPLETE[/green]."
    )
    while typer.confirm("Re-check permissions now?", default=True):
        latest = recheck()
        render_doctor(latest, OutputFormat.table)
        perm = next((c for c in latest if c.name == "aws-permissions"), None)
        if perm is None:
            return check
        check = perm
        if perm.status == OK:
            console.print("[bold green]Permissions are ready.[/bold green]")
            return perm
        console.print(f"[yellow]Not yet. {_PROPAGATION_NOTE}[/yellow]")
    return check


def render_permission_help(check: Check) -> None:
    console.print("\n[bold]Grant ThingFlash its AWS permissions[/bold]")
    if check.url:
        console.print(
            "  [bold]Option A[/bold] (recommended): open this link while signed in to the AWS "
            "console as an administrator. It creates a CloudFormation stack that attaches "
            "the ThingFlash policy to your CLI identity:"
        )
        # soft_wrap keeps the URL on one line so it stays clickable/copyable.
        console.print(f"\n{check.url}\n", soft_wrap=True, style="cyan")
        console.print(
            f"  [dim]Template: {bootstrap.template_url()}  "
            "(or `thingflash permissions --template` to upload it yourself)[/dim]"
        )
        console.print(
            "  [bold]Option B[/bold]: [cyan]thingflash doctor --fix[/cyan] "
            "(only if this identity may already write IAM)."
        )
        console.print(
            "  [bold]Option C[/bold]: [cyan]thingflash permissions[/cyan] "
            "prints the policy to attach by hand."
        )
    elif check.hint:
        console.print(f"  {check.hint}")


def summarize(checks: list[Check]) -> bool:
    pending = [c for c in checks if c.status != OK]
    if not pending:
        console.print("\n[bold green]All set.[/bold green] Next: [cyan]thingflash plan[/cyan]")
        return True
    names = ", ".join(c.name for c in pending)
    console.print(
        f"\n[yellow]Still to do: {names}.[/yellow] Re-run [cyan]thingflash doctor[/cyan] "
        "any time to check again."
    )
    return False
