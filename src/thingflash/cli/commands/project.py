from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import typer

from thingflash.aws import auth, bootstrap, permissions
from thingflash.cli import output, setup
from thingflash.cli.common import ExitCode, ManifestOption, OutputFormat, OutputOption, YesOption
from thingflash.cli.output import console
from thingflash.core import constants, doctor, executor, registry, scaffold, state, tools
from thingflash.core.errors import ManifestValidationError, ThingFlashError
from thingflash.core.manifest import Manifest, load_manifest
from thingflash.core.scaffold import ProjectConfig


def register(app: typer.Typer) -> None:
    app.command(
        "init", help="Set up tools, AWS credentials, permissions and a new project (wizard)."
    )(init)
    app.command(
        "login",
        help="Sign in to AWS with your console credentials (`aws login`); no access keys.",
    )(login_cmd)
    app.command("doctor", help="Check tools, AWS credentials and permissions; help fix problems.")(
        doctor_cmd
    )
    app.command("permissions", help="Print the IAM policy ThingFlash needs.")(permissions_cmd)
    app.command("validate", help="Validate the manifest.")(validate_cmd)
    app.command("plan", help="Show what apply would change (no changes made).")(plan_cmd)
    app.command("apply", help="Create/update the project's IoT resources in AWS.")(apply_cmd)
    app.command("status", help="Show the project's resources and devices.")(status_cmd)
    app.command("destroy", help="Delete everything this project created in AWS.")(destroy_cmd)


def init(
    name: str | None = typer.Option(None, "--name", help="Project name."),
    region: str | None = typer.Option(None, "--region", help="AWS region, e.g. ap-northeast-2."),
    thing_type: str | None = typer.Option(None, "--thing-type", help="Default Thing type."),
    environment: str | None = typer.Option(
        None, "--environment", "-e", help="development | staging | production."
    ),
    profile: str | None = typer.Option(
        None, "--profile", help="AWS credentials profile. Default: default."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing thingflash.yaml."),
    skip_aws: bool = typer.Option(
        False, "--skip-aws", help="Only create the project; skip AWS credential/permission setup."
    ),
    yes: bool = YesOption,
    out: OutputFormat = OutputOption,
) -> None:
    interactive = setup.is_interactive(yes=yes, out=out)
    guided = interactive and not skip_aws
    total = 4 if guided else 2

    # 1. Terminal tools -------------------------------------------------------
    if out == OutputFormat.table:
        setup.step(1, total, "Check terminal tools")
        tool_checks = tools.check_tools()
        output.render_doctor(tool_checks, out)
        # When guided, the AWS CLI is handled in the sign-in step (only if needed).
        offer = [c for c in tool_checks if not (guided and c.name == tools.AWS_CLI.name)]
        setup.offer_tool_installs(offer, interactive=interactive)
        setup.step(2, total, "Create the project")

    # 2. Project files --------------------------------------------------------
    manifest_path = Path.cwd() / constants.MANIFEST_FILENAME
    if interactive and manifest_path.exists() and not force:
        manifest = _load_or_exit(manifest_path)
        console.print(
            f"  [dim]Using existing {constants.MANIFEST_FILENAME} "
            f"(project: {manifest.metadata.name}). Pass --force to recreate it.[/dim]"
        )
        region, profile = region or manifest.aws.region, profile or manifest.aws.profile
    else:
        config = _collect_project_config(
            name, region, thing_type, environment, profile, interactive=interactive
        )
        region, profile = config.region, config.profile
        result = scaffold.init_project(config, force=force)
        output.render_init_result(result, out, next_steps=not guided)

    if not guided:
        return

    # 3. Sign in --------------------------------------------------------------
    setup.step(3, total, f"Sign in to AWS (profile: {profile}, region: {region})")
    signed = setup.ensure_signed_in(profile, region)
    if signed is None:
        console.print(
            "\nRun [cyan]thingflash login[/cyan] (or [cyan]thingflash init[/cyan] again) "
            "when you are ready to sign in."
        )
        return
    if signed.profile and signed.profile != profile:
        _use_profile(manifest_path, profile, signed.profile, ask=False)

    # 4. IAM permissions ------------------------------------------------------
    setup.step(4, total, "AWS permissions")
    if not setup.ensure_permissions(signed, region):
        console.print(f"\n[yellow]Permissions are not ready yet.[/yellow] {setup.FINISH_LATER}")


def _collect_project_config(
    name: str | None,
    region: str | None,
    thing_type: str | None,
    environment: str | None,
    profile: str | None,
    *,
    interactive: bool,
) -> ProjectConfig:
    def ask(value: str | None, prompt: str, default: str) -> str:
        if value is not None:
            return value
        return str(typer.prompt(prompt, default=default)) if interactive else default

    default_region = (
        os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or constants.DEFAULT_REGION
    )
    default_profile = os.environ.get("AWS_PROFILE", constants.DEFAULT_PROFILE)
    return ProjectConfig(
        name=ask(name, "Project name", _default_name()),
        region=ask(region, "AWS region", default_region),
        thing_type=ask(thing_type, "Default Thing type", constants.DEFAULT_THING_TYPE),
        environment=ask(environment, "Environment", constants.DEFAULT_ENVIRONMENT),
        profile=ask(profile, "AWS profile", default_profile),
    )


def login_cmd(
    profile: str | None = typer.Option(
        None, "--profile", help="AWS profile to sign in to. Default: the manifest's, or default."
    ),
    region: str | None = typer.Option(
        None, "--region", help="AWS region. Default: the manifest's, or us-east-1."
    ),
    remote: bool | None = typer.Option(
        None,
        "--remote/--no-remote",
        help="Sign in from another device (no local browser). Default: detected.",
    ),
    yes: bool = YesOption,
) -> None:
    profile, region = _aws_defaults(profile, region)
    interactive = not yes and sys.stdin.isatty()
    sso = auth.profile_kind(profile) == "sso"
    cli = setup.ensure_aws_cli(interactive=interactive, require_login=not sso)
    if cli is None or not (sso or cli.supports_login):
        console.print("Install or upgrade the AWS CLI, then run [cyan]thingflash login[/cyan].")
        raise typer.Exit(ExitCode.ERROR)
    signed = setup.sign_in(profile, region, cli=cli, remote=remote)
    if signed is None:
        raise typer.Exit(ExitCode.ERROR)
    if signed.profile and signed.profile != profile:
        _use_profile(
            Path.cwd() / constants.MANIFEST_FILENAME, profile, signed.profile, ask=interactive
        )
    console.print("Next: [cyan]thingflash doctor[/cyan]")


def _use_profile(manifest_path: Path, old: str, new: str, *, ask: bool) -> None:
    """After signing in to a different profile, point the project (if any) at it."""
    name = constants.MANIFEST_FILENAME
    manifest = None
    if manifest_path.exists():
        try:
            manifest = load_manifest(manifest_path)
        except ThingFlashError:
            manifest = None
    if manifest is None or manifest.aws.profile != old:
        console.print(
            f"  Use this sign-in with [cyan]--profile {new}[/cyan], or set "
            f"[cyan]profile: {new}[/cyan] under [cyan]aws:[/cyan] in your {name}."
        )
        return
    if ask and not typer.confirm(f"  Switch {name} to profile '{new}'?", default=True):
        console.print(f"  [dim]{name} still uses profile '{old}' (its access keys).[/dim]")
        return
    if scaffold.set_manifest_profile(manifest_path, old, new):
        console.print(f"  [green]✓[/green] {name} now uses profile [bold]{new}[/bold].")
    else:
        console.print(
            f"  [yellow]Could not update {name}.[/yellow] Set [cyan]profile: {new}[/cyan] "
            "under [cyan]aws:[/cyan] yourself."
        )


def _aws_defaults(profile: str | None, region: str | None) -> tuple[str, str]:
    manifest: Manifest | None = None
    path = Path.cwd() / constants.MANIFEST_FILENAME
    if path.exists():
        try:
            manifest = load_manifest(path)
        except ThingFlashError:
            manifest = None
    profile = (
        profile
        or (manifest.aws.profile if manifest else None)
        or os.environ.get("AWS_PROFILE")
        or constants.DEFAULT_PROFILE
    )
    region = (
        region
        or (manifest.aws.region if manifest else None)
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or constants.DEFAULT_REGION
    )
    return profile, region


def doctor_cmd(
    profile: str | None = typer.Option(
        None, "--profile", help="AWS profile to check (overrides the manifest)."
    ),
    region: str | None = typer.Option(
        None, "--region", help="AWS region to check (overrides the manifest)."
    ),
    skip_aws: bool = typer.Option(
        False, "--skip-aws", help="Skip the AWS credential and permission checks (offline)."
    ),
    fix: bool = typer.Option(
        False,
        "--fix",
        help="Create and attach the required IAM policy to your identity if any are missing.",
    ),
    yes: bool = YesOption,
    out: OutputFormat = OutputOption,
) -> None:
    interactive = setup.is_interactive(yes=yes, out=out)
    checks = doctor.run_checks(profile=profile, region=region, skip_aws=skip_aws)
    output.render_doctor(checks, out)

    perm = doctor.find(checks, "aws-permissions")
    if perm is not None and doctor.permissions_need_fix(checks):
        if fix and _fix_permissions(profile=profile, region=region, yes=yes, out=out):
            return
        if out == OutputFormat.table:

            def recheck() -> doctor.Check:
                latest = doctor.find(doctor.check_aws(profile=profile, region=region), perm.name)
                return latest or perm

            latest = setup.offer_permission_fix(perm, interactive=interactive, recheck=recheck)
            if latest.status == constants.OK:
                console.print("[bold green]Permissions are ready.[/bold green]")
            checks = [latest if c.name == "aws-permissions" else c for c in checks]
        if fix:
            raise typer.Exit(ExitCode.ERROR)

    if doctor.has_failures(checks):
        raise typer.Exit(ExitCode.ERROR)


def _fix_permissions(
    *, profile: str | None, region: str | None, yes: bool, out: OutputFormat
) -> bool:
    output.confirm_or_exit(
        f"Create and attach the '{permissions.POLICY_NAME}' policy to your IAM identity?",
        yes=yes,
    )
    try:
        fix_result = doctor.fix_permissions(profile=profile, region=region)
    except ThingFlashError as exc:
        output.error(exc)
        return False
    output.render_permission_fix(fix_result, out)
    return True


def permissions_cmd(
    template: bool = typer.Option(
        False,
        "--template",
        help="Print the CloudFormation bootstrap template instead of the IAM policy.",
    ),
    out: OutputFormat = OutputOption,
) -> None:
    if template:
        print(bootstrap.render_template(), end="")
        return
    document = permissions.build_policy_document()
    output.render_permissions(document, permissions.POLICY_NAME, out)


def validate_cmd(
    manifest_path: Path = ManifestOption,
    out: OutputFormat = OutputOption,
) -> None:
    manifest = _load_or_exit(manifest_path)
    output.render_validate(manifest, out)


def plan_cmd(
    manifest_path: Path = ManifestOption,
    out: OutputFormat = OutputOption,
) -> None:
    manifest = _load_or_exit(manifest_path)
    plan = executor.plan(manifest)
    output.render_plan(plan, out)


def apply_cmd(
    manifest_path: Path = ManifestOption,
    allow_rule_overlap: bool = typer.Option(
        False,
        "--allow-rule-overlap",
        help="Apply even if an existing IoT topic rule matches this project's topics.",
    ),
    yes: bool = YesOption,
    out: OutputFormat = OutputOption,
) -> None:
    manifest = _load_or_exit(manifest_path)
    plan = executor.plan(manifest)
    target = executor.connect(manifest)
    if out == OutputFormat.table:
        output.render_target(target, manifest.prefix)
        output.render_plan(plan, out)
    if plan.has_changes:
        output.confirm_or_exit(
            f"Apply these changes to AWS account {target.account} ({target.region})?", yes=yes
        )
    result = executor.apply(manifest, target, allow_rule_overlap=allow_rule_overlap)
    output.render_apply(result, out)


def status_cmd(
    manifest_path: Path = ManifestOption,
    out: OutputFormat = OutputOption,
) -> None:
    manifest = _load_or_exit(manifest_path)
    output.render_status(manifest.prefix, state.load_applied(), registry.list_things(), out)


def destroy_cmd(
    manifest_path: Path = ManifestOption,
    yes: bool = YesOption,
    out: OutputFormat = OutputOption,
) -> None:
    manifest = _load_or_exit(manifest_path)
    applied = state.load_applied()
    things = registry.list_things()
    if not applied and not things:
        output.render_destroy(executor.DestroyResult(), out)
        return
    target = executor.connect(manifest)
    if out == OutputFormat.table:
        output.render_target(target, manifest.prefix)
        output.render_destroy_preview(applied, things, out)
    output.confirm_or_exit(
        f"Delete these resources from AWS account {target.account} ({target.region})?", yes=yes
    )
    output.render_destroy(executor.destroy(manifest, target), out)


def _load_or_exit(path: Path) -> Manifest:
    try:
        return load_manifest(path)
    except ManifestValidationError as exc:
        output.error(exc)
        raise typer.Exit(ExitCode.VALIDATION_FAILED) from exc


def _default_name() -> str:
    raw = Path.cwd().name
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "-", raw).strip("-_")
    return cleaned or "thingflash-project"
