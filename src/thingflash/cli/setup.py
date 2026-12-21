from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import boto3
import typer

from thingflash.aws import auth, bootstrap, credentials, login, permissions, sts
from thingflash.aws.session import (
    AWSConfigError,
    AWSSessionExpiredError,
    AWSUnavailableError,
    IamWriteNotAllowedError,
    build_session,
)
from thingflash.cli.common import OutputFormat
from thingflash.cli.output import console
from thingflash.core import awscli, doctor, tools
from thingflash.core.checks import Check
from thingflash.core.constants import OK
from thingflash.core.errors import ThingFlashError

_PROPAGATION_NOTE = "IAM changes can take 10-30 seconds to apply."
POLL_INTERVAL_S = 5.0
POLL_TIMEOUT_S = 600.0
FINISH_LATER = "Finish later with `thingflash doctor`."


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


@dataclass
class SignedIn:
    session: boto3.session.Session
    identity: sts.Identity
    # The profile these credentials came from. `aws login` may use a different one
    # than asked for (see login_profile), and the manifest has to follow it.
    profile: str | None = None


def ensure_signed_in(
    profile: str, region: str, *, interactive: bool = True, remote: bool | None = None
) -> SignedIn | None:
    """Get working credentials, stopping at the first source that works:

    a) credentials that already work (env vars, profile, SSO, login session,
       EC2/ECS/container role) -> nothing to do;
    b) `aws login` (installs/upgrades the AWS CLI first, if the user agrees);
    c) access keys pasted at the prompt (CI, or no second device).
    """
    try:
        found = existing_credentials(profile, region)
    except AWSUnavailableError as exc:
        console.print(f"  [red]{exc.message}[/red]" + (f" {exc.hint}" if exc.hint else ""))
        return None
    if found is not None:
        report_identity(found, profile, region)
        return found

    console.print(f"  No working AWS credentials for profile [bold]{profile}[/bold] yet.")
    sso = auth.profile_kind(profile) == "sso"
    target = profile if sso else login_profile(profile)
    if target != profile:
        # A previous `thingflash login` may already have signed in to the login profile.
        found = existing_credentials(target, region)
        if found is not None:
            report_identity(found, target, region)
            return found
    cli = ensure_aws_cli(interactive=interactive, require_login=not sso)
    if cli is not None and (sso or cli.supports_login):
        signed = sign_in(profile, region, cli=cli, remote=remote)
        if signed is not None:
            return signed
    return sign_in_with_keys(profile, region, cli=cli, interactive=interactive)


def existing_credentials(profile: str, region: str) -> SignedIn | None:
    """Credentials that already work, verified with sts:GetCallerIdentity.

    Raises AWSUnavailableError only when AWS cannot be reached at all.
    """
    try:
        with console.status("Looking for AWS credentials…"):
            session = build_session(profile=profile, region=region)
            identity = sts.get_caller_identity(session)
    except AWSConfigError:
        return None
    except AWSSessionExpiredError:
        console.print("  [yellow]Your AWS session has expired; sign in again.[/yellow]")
        return None
    except AWSUnavailableError as exc:
        if exc.code in {sts.NO_CREDENTIALS, sts.REJECTED}:
            return None
        raise
    return SignedIn(session, identity, profile)


def login_profile(profile: str) -> str:
    """The profile `aws login` should write to.

    `aws login` refuses a profile that already holds access keys, so sign in to a
    separate profile next to it and leave the keys alone: `thingflash` for
    `default`, `<profile>-login` otherwise.
    """
    if auth.profile_kind(profile) != "keys":
        return profile
    base = "thingflash" if profile == "default" else f"{profile}-login"
    name, n = base, 2
    while auth.profile_kind(name) == "keys":
        name, n = f"{base}-{n}", n + 1
    return name


def sign_in(
    profile: str, region: str, *, cli: awscli.AwsCli, remote: bool | None = None
) -> SignedIn | None:
    """Run `aws login` (or `aws sso login` for SSO profiles), then verify with STS.

    The returned SignedIn.profile may differ from `profile` (see login_profile).
    """
    sso = auth.profile_kind(profile) == "sso"
    if not sso:
        target = login_profile(profile)
        if target != profile:
            console.print(
                f"  Profile [bold]{profile}[/bold] already has access keys, and `aws login` "
                f"will not replace them. Signing in to profile [bold]{target}[/bold] instead "
                "(your keys stay untouched)."
            )
            profile = target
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
        explain_login_failure(result, profile)
        return None
    try:
        return verify_identity(profile, region)
    except ThingFlashError as exc:
        console.print(f"  [red]{exc.message}[/red]" + (f" {exc.hint}" if exc.hint else ""))
        return None


def explain_login_failure(result: login.LoginResult, profile: str) -> None:
    if result.profile_has_keys:
        console.print(
            f"  [red]Profile '{profile}' already has access keys, so `aws login` refused it.[/red]"
            f" Run [cyan]thingflash login --profile {profile}-login[/cyan] to sign in to a "
            "separate profile."
        )
        return
    if not result.missing_permission:
        console.print(
            f"  [red]`aws login` did not finish (exit code {result.exit_code}); "
            "see its message above.[/red]"
        )
        return
    console.print(
        f"  [red]AWS refused the sign-in: this IAM user lacks the AWS managed policy "
        f"[bold]{login.SIGNIN_POLICY}[/bold].[/red]"
    )
    console.print(
        "  An administrator can attach it in the IAM console (Users → your user → "
        "Add permissions), or with:\n"
        f"    aws iam attach-user-policy --user-name <your-user> "
        f"--policy-arn {login.SIGNIN_POLICY_ARN}\n"
        "  The root user needs nothing extra. Then run [cyan]thingflash login[/cyan] again."
    )


def verify_identity(profile: str, region: str) -> SignedIn:
    session = build_session(profile=profile, region=region)
    signed = SignedIn(session, sts.get_caller_identity(session), profile)
    report_identity(signed, profile, region)
    return signed


def report_identity(signed: SignedIn, profile: str, region: str) -> None:
    identity = signed.identity
    info = auth.describe(signed.session)
    console.print(
        f"  [green]✓[/green] Signed in as [bold]{_short_arn(identity.arn)}[/bold] in account "
        f"{identity.account} ({region}){_how(info)}"
    )
    keys_shadow_login = auth.profile_kind(profile) == "login"
    if info is not None and info.method == "shared-credentials-file" and keys_shadow_login:
        console.print(
            f"  [yellow]Profile '{profile}' also has access keys in "
            f"{credentials.credentials_file()}; AWS tools use those before your sign-in.[/] "
            "Remove them (or use another --profile) to stop using long-lived keys."
        )
    if info is not None and info.long_lived:
        console.print(
            "  [dim]Tip: `thingflash login` signs in without long-lived access keys.[/dim]"
        )
    if identity.arn.endswith(":root"):
        warn_root()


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


# --- access keys (fallback) -----------------------------------------------------

_CHOICE_KEYS = "keys"
_CHOICE_SSO = "sso"
_CHOICE_SKIP = "skip"


def sign_in_with_keys(
    profile: str, region: str, *, cli: awscli.AwsCli | None, interactive: bool
) -> SignedIn | None:
    if not interactive:
        console.print(
            "  Run [cyan]thingflash login[/cyan] in a terminal, or provide credentials "
            "(AWS_PROFILE / AWS_ACCESS_KEY_ID, or an instance role)."
        )
        return None
    choices = [_CHOICE_KEYS, _CHOICE_SKIP]
    if cli is not None and cli.version is not None and cli.version >= (2, 0, 0):
        choices.insert(1, _CHOICE_SSO)
    sso = "   [bold]sso[/bold] = IAM Identity Center" if _CHOICE_SSO in choices else ""
    console.print(
        "\n  You can still connect with an IAM access key (fine for CI or without a second "
        f"device).\n  [bold]keys[/bold] = paste an access key{sso}   "
        "[bold]skip[/bold] = do it later"
    )
    choice, key_id = prompt_choice("  How do you want to continue?", choices, default=_CHOICE_KEYS)
    if choice == _CHOICE_SKIP:
        return None
    if choice == _CHOICE_SSO and cli is not None:
        subprocess.run([cli.path, "configure", "sso", "--profile", profile], check=False)
        try:
            return verify_identity(profile, region)
        except ThingFlashError as exc:
            console.print(f"  [red]{exc.message}[/red]")
            return None
    return prompt_access_keys(profile, region, key_id=key_id)


def prompt_choice(question: str, choices: list[str], *, default: str) -> tuple[str, str | None]:
    """Ask for one of `choices`. A pasted access key ID means "keys" (and is that key ID)."""
    options = "/".join(choices)
    while True:
        raw = str(typer.prompt(f"{question} [{options}]", default=default)).strip()
        if auth.ACCESS_KEY_ID_RE.match(raw):
            return _CHOICE_KEYS, raw
        if raw.lower() in choices:
            return raw.lower(), None
        # Never repeat what was typed: it may be a secret pasted in the wrong place.
        console.print(f"  [red]Please type one of: {options}[/red]")


def _show_key_instructions() -> None:
    console.print(
        "\n  To create an access key for your IAM user:\n"
        f"    1. Open [link={credentials.IAM_USERS_URL}]{credentials.IAM_USERS_URL}[/link]\n"
        "    2. Pick your user (or create one) → [bold]Security credentials[/bold]"
        " → [bold]Create access key[/bold]\n"
        "    3. Choose [bold]Command Line Interface (CLI)[/bold] and copy both keys.\n"
        "  [dim]Avoid using root user keys.[/dim]"
    )


def prompt_access_keys(profile: str, region: str, *, key_id: str | None = None) -> SignedIn | None:
    if key_id is None:
        _show_key_instructions()
    for _attempt in range(3):
        if key_id is None:
            key_id = str(typer.prompt("  AWS Access Key ID")).strip()
        secret = str(typer.prompt("  AWS Secret Access Key", hide_input=True))
        token = None
        if key_id.startswith("ASIA"):
            token = str(typer.prompt("  AWS Session Token (temporary keys)", hide_input=True))
        try:
            saved = credentials.save_profile(profile, key_id, secret, region, session_token=token)
        except ThingFlashError as exc:
            console.print(f"  [red]{exc.message}[/red]" + (f" {exc.hint}" if exc.hint else ""))
            key_id = None
            continue
        console.print(
            f"  [green]✓[/green] Saved profile [bold]{saved.profile}[/bold] to "
            f"{saved.credentials_file} and {saved.config_file}"
        )
        try:
            return verify_identity(profile, region)
        except AWSSessionExpiredError:
            console.print("  [red]These temporary keys have expired. Try again.[/red]")
        except AWSUnavailableError as exc:
            if exc.code != sts.REJECTED:
                console.print(f"  [red]{exc.message}[/red]")
                return None
            console.print("  [red]AWS rejected these keys. Check them and try again.[/red]")
        key_id = None
    return None


# --- permissions ---------------------------------------------------------------


def ensure_permissions(signed: SignedIn, region: str, *, interactive: bool = True) -> bool:
    """Make sure ThingFlash's permissions are in place for the signed-in identity.

    Already allowed -> done. Can write IAM -> attach the policy after one confirmation.
    Otherwise -> print the pre-filled CloudFormation link and wait for it to be used.
    """
    session, identity = signed.session, signed.identity

    def recheck() -> Check:
        return doctor.check_permissions(session, identity, region)

    if identity.arn.endswith(":root"):
        console.print("  Root can do everything; there is nothing to grant.")
        return _permissions_ready()
    with console.status("Checking ThingFlash permissions…"):
        check = recheck()
    if check.status == OK:
        return _permissions_ready()
    if not check.fixable:
        console.print(
            f"  [yellow]{check.detail}[/yellow]" + (f" {check.hint}" if check.hint else "")
        )
        return False
    console.print(f"  [yellow]{check.detail[:1].upper()}{check.detail[1:]}.[/yellow]")

    principal = sts.parse_principal(identity.arn)
    if interactive and principal is not None:
        with console.status("Checking whether this identity may manage IAM…"):
            can_write = doctor.can_write_iam(session, identity)
        if can_write and typer.confirm(
            f"  Attach the {permissions.POLICY_NAME} policy to IAM {principal.type} "
            f"'{principal.name}' in account {identity.account}?",
            default=True,
        ):
            try:
                with console.status("Granting ThingFlash permissions…"):
                    fix = doctor.attach_thingflash_policy(session, identity)
            except IamWriteNotAllowedError as exc:
                console.print(f"  [yellow]{exc.message}[/yellow] Use the link below instead.")
            else:
                console.print(
                    f"  [green]✓[/green] Attached {fix.policy_name} to {fix.principal_type} "
                    f"[bold]{fix.principal_name}[/bold]. {_PROPAGATION_NOTE}"
                )
                if wait_for_permissions(recheck, check).status == OK:
                    return _permissions_ready()
                return False

    latest = offer_permission_fix(check, interactive=interactive, recheck=recheck)
    return _permissions_ready() if latest.status == OK else False


def _permissions_ready() -> bool:
    console.print("  [green]✓[/green] Permissions ready. Next: [cyan]thingflash plan[/cyan]")
    return True


def offer_permission_fix(
    check: Check,
    *,
    interactive: bool,
    recheck: Callable[[], Check],
) -> Check:
    render_permission_help(check)
    if not interactive:
        return check
    if check.url and not login.needs_remote():
        open_now = typer.confirm("Open this link in your browser now?", default=True)
        if open_now and not webbrowser.open(check.url):
            console.print("  [yellow]Could not open a browser. Copy the link above.[/yellow]")
    if check.url:
        console.print(
            "\nIn the AWS console: tick [bold]I acknowledge that AWS CloudFormation might "
            "create IAM resources[/bold] and click [bold]Create stack[/bold]. "
            "ThingFlash notices when it is done."
        )
    return wait_for_permissions(recheck, check)


def wait_for_permissions(
    recheck: Callable[[], Check],
    initial: Check,
    *,
    interval: float = POLL_INTERVAL_S,
    timeout: float = POLL_TIMEOUT_S,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> Check:
    """Re-check every `interval` seconds until permissions work, time runs out or Ctrl+C."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    latest = initial
    start = clock()
    label = "Waiting for ThingFlash permissions… (Ctrl+C to stop)"
    try:
        with console.status(label) as status:
            while True:
                sleep(interval)
                latest = recheck()
                if latest.status == OK:
                    return latest
                elapsed = clock() - start
                if elapsed >= timeout:
                    break
                status.update(f"{label}  {int(elapsed) // 60}m {int(elapsed) % 60:02d}s")
    except KeyboardInterrupt:
        console.print(f"\n  [yellow]Stopped waiting.[/yellow] {FINISH_LATER}")
        return latest
    minutes = int(timeout // 60)
    console.print(f"  [yellow]Still not ready after {minutes} minutes.[/yellow] {FINISH_LATER}")
    return latest


def render_permission_help(check: Check) -> None:
    console.print("\n[bold]Grant ThingFlash its AWS permissions[/bold]")
    if check.url:
        console.print(
            "  Open this pre-filled link while signed in to the AWS console as an "
            "administrator (or send it to one). It creates a CloudFormation stack that "
            "attaches the ThingFlash policy to your identity:"
        )
        # soft_wrap keeps the URL on one line so it stays clickable/copyable.
        console.print(f"\n{check.url}\n", soft_wrap=True, style="cyan", highlight=False)
        console.print(
            f"  [dim]Template: {bootstrap.template_url()}  "
            "(or `thingflash permissions --template` to upload it yourself)[/dim]"
        )
        console.print(
            "  [dim]Alternatives: `thingflash doctor --fix` (if this identity may write IAM), "
            "or `thingflash permissions` for the policy to attach by hand.[/dim]"
        )
    elif check.hint:
        console.print(f"  {check.hint}")
