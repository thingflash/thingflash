from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable

import typer

from thingflash.aws import bootstrap, credentials
from thingflash.cli.common import OutputFormat
from thingflash.cli.output import console, render_doctor
from thingflash.core import tools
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
