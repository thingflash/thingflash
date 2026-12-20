import json
import sys
from collections.abc import Sequence
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from thingflash.cli.common import ExitCode, OutputFormat

console = Console()
econsole = Console(stderr=True)


def render(data: Any, fmt: OutputFormat, table_columns: Sequence[str] | None = None) -> None:
    if fmt == OutputFormat.json:
        print(json.dumps(_to_dict(data), indent=2, default=str))
        return

    if isinstance(data, list) and table_columns:
        table = Table(*[c.replace("_", " ").title() for c in table_columns])
        for item in data:
            table.add_row(*[str(getattr(item, c, "")) for c in table_columns])
        console.print(table)
    else:
        console.print(data)


def render_things(
    things: Any, fmt: OutputFormat, table_columns: Sequence[str] | None = None
) -> None:
    render(things, fmt, table_columns=table_columns)


def success(message: str) -> None:
    econsole.print(f"[green]{message}[/green]")


def render_init_result(result: Any, fmt: OutputFormat, *, next_steps: bool = True) -> None:
    if fmt == OutputFormat.json:
        render(result, fmt)
        return

    console.print(f"[bold green]Initialized ThingFlash project '{result.project}'[/bold green]")
    for path in result.created:
        console.print(f"  [green]create[/green]  {path}")
    for path in result.updated:
        console.print(f"  [yellow]update[/yellow]  {path}")
    for path in result.skipped:
        console.print(f"  [dim]skip  [/dim]  {path}")
    if not next_steps:
        return
    console.print(
        "\nNext: [cyan]thingflash doctor[/cyan] -> "
        "[cyan]thingflash validate[/cyan] -> "
        "[cyan]thingflash plan[/cyan] -> [cyan]thingflash apply[/cyan]"
    )


def error(err: Any) -> None:
    econsole.print(f"[red]Error: [{err.code}] {err.message}[/red]")
    if getattr(err, "hint", None):
        econsole.print(f"[yellow]Hint: {err.hint}[/yellow]")


def render_validate(manifest: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render({"valid": True, "project": manifest.metadata.name}, fmt)
        return
    name = manifest.metadata.name
    console.print(f"[green]Manifest is valid[/green] (project: [bold]{name}[/bold])")


def render_doctor(checks: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(checks, fmt)
        return
    if not checks:
        return
    table = Table("Check", "Status", "Detail")
    styles = {"ok": "green", "warn": "yellow", "fail": "red"}
    for check in checks:
        style = styles.get(check.status, "white")
        detail = check.detail + (f" — {check.hint}" if check.hint else "")
        table.add_row(check.name, f"[{style}]{check.status.upper()}[/{style}]", detail)
    console.print(table)


def render_permissions(document: dict[str, Any], policy_name: str, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        print(json.dumps(document, indent=2))
        return

    console.print(
        f"[bold]Attach these permissions to your IAM identity[/bold] "
        f"(policy: [cyan]{policy_name}[/cyan])\n"
    )
    console.print("[dim]# 1. Save the policy document[/dim]")
    console.print(f"thingflash permissions -o json > {policy_name}.json\n")
    console.print("[dim]# 2. Create the policy and attach it to your user (or role)[/dim]")
    console.print(
        f"aws iam create-policy --policy-name {policy_name} "
        f"--policy-document file://{policy_name}.json"
    )
    console.print(
        f"aws iam attach-user-policy --user-name <your-user> "
        f"--policy-arn arn:aws:iam::<account-id>:policy/{policy_name}\n"
    )
    console.print("[dim]Policy document:[/dim]")
    console.print(json.dumps(document, indent=2))
    console.print(
        "\n[dim]Tip: `thingflash doctor --fix` does steps 1-2 for you "
        "if you have IAM write access.[/dim]"
    )


def render_permission_fix(fix: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(fix, fmt)
        return
    console.print(
        f"[bold green]Attached[/bold green] policy [cyan]{fix.policy_name}[/cyan] "
        f"to {fix.principal_type} [bold]{fix.principal_name}[/bold]."
    )
    console.print(f"  [dim]{fix.policy_arn}[/dim]")
    console.print("\nRe-run [cyan]thingflash doctor[/cyan] to confirm all checks pass.")


def render_plan(plan: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(plan, fmt)
        return
    styles = {"+": "green", "~": "yellow", "-": "red", " ": "dim"}
    for action in plan.actions:
        style = styles.get(action.prefix, "white")
        console.print(f"  [{style}]{action.prefix}[/{style}] {action.resource_type}  {action.name}")
    for warning in plan.warnings:
        econsole.print(f"[yellow]! {warning}[/yellow]")
    if not plan.has_changes:
        console.print("[dim]No changes. Infrastructure is up to date.[/dim]")
    else:
        console.print(f"\nPlan: [bold]{len(plan.changes)}[/bold] change(s).")


def render_target(target: Any, prefix: str) -> None:
    profile = target.profile or "default"
    console.print(
        f"[bold]AWS account[/bold] {target.account}  [bold]identity[/bold] {target.principal}  "
        f"[bold]region[/bold] {target.region}  [bold]profile[/bold] {profile}"
    )
    console.print(f"[bold]Project prefix[/bold] [cyan]{prefix}[/cyan]\n")


def render_apply(result: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(
            {
                "applied": result.applied,
                "changes": result.plan.changes,
                "forgotten": result.forgotten,
            },
            fmt,
        )
        return
    for resource in result.forgotten:
        econsole.print(f"[yellow]Removed from local state only: {resource.name}[/yellow]")
    if result.plan.has_changes:
        console.print(
            f"\n[bold green]Apply complete.[/bold green] {len(result.plan.changes)} change(s)."
        )
    console.print("Next: [cyan]thingflash things create <device-name>[/cyan]")


def render_destroy_preview(applied: Any, things: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        return
    console.print("[bold]The following will be deleted from AWS:[/bold]")
    for thing in things:
        console.print(f"  [red]-[/red] IoT::Thing  {thing.thing_name}  (+ certificate)")
    for resource in applied:
        console.print(f"  [red]-[/red] {resource.type}  {resource.name}")


def render_status(prefix: str, applied: Any, things: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render({"prefix": prefix, "resources": applied, "things": things}, fmt)
        return
    console.print(f"Project prefix: [cyan]{prefix}[/cyan]")
    if not applied and not things:
        console.print("[dim]Nothing deployed yet. Run `thingflash apply`.[/dim]")
        return
    table = Table("Resource Type", "Name", "Status")
    for resource in applied:
        table.add_row(resource.type, resource.name, resource.status or "applied")
    for thing in things:
        table.add_row("IoT::Thing", thing.thing_name, f"device '{thing.name}'")
    console.print(table)


def render_destroy(result: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(result, fmt)
        return
    if not result.removed and not result.pending:
        console.print("[dim]Nothing to destroy.[/dim]")
        return
    for item in result.removed:
        console.print(f"  [red]deleted[/red]  {item}")
    console.print(f"[bold]Destroyed[/bold] {len(result.removed)} resource(s).")
    for resource in result.pending:
        console.print(
            f"[yellow]{resource.type} {resource.name} is deprecated; AWS only allows deleting it "
            "5 minutes later. Run `thingflash destroy` again then.[/yellow]"
        )


def render_device(info: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(
            {
                "thing": info.thing,
                "endpoint": info.endpoint,
                "topics": info.topics,
                "files": {k: f"{info.thing.files_dir}/{v}" for k, v in info.files.items()},
            },
            fmt,
        )
        return
    thing = info.thing
    console.print(f"[bold green]Created device[/bold green] [bold]{thing.thing_name}[/bold]")
    console.print(f"  certificate  {thing.certificate_id[:16]}… (active)")
    console.print(f"  groups       {', '.join(thing.groups)}")
    console.print(f"  endpoint     {info.endpoint}:8883")
    console.print(f"  client ID    {thing.thing_name}")
    for key, topic in info.topics.items():
        console.print(f"  topic        {key}: {topic}")
    console.print(f"\n[bold]Credentials downloaded to[/bold] {thing.files_dir}/")
    for name in info.files.values():
        console.print(f"  {name}")
    console.print("  device.json")
    console.print(
        "[yellow]private.pem.key is the device's secret and cannot be downloaded again. "
        "Copy it to the device and never commit it.[/yellow]"
    )
    console.print(f"\nNext: [cyan]thingflash mqtt test {thing.name}[/cyan]")


def render_mqtt_check(result: Any, fmt: OutputFormat) -> None:
    if fmt == OutputFormat.json:
        render(result, fmt)
        return
    console.print(f"Device [bold]{result.client_id}[/bold] → {result.endpoint}:8883")
    for step in result.steps:
        mark = "[green]✓[/green]" if step.ok else "[red]✗[/red]"
        console.print(f"  {mark} {step.name:<16} {step.detail}")
    if result.ok:
        console.print("[bold green]MQTT works end to end.[/bold green]")


def confirm_or_exit(question: str, *, yes: bool) -> None:
    if yes:
        return
    if not sys.stdin.isatty():
        econsole.print("[red]Confirmation required but no TTY. Use --yes.[/red]")
        raise typer.Exit(ExitCode.APPROVAL_REQUIRED)
    if not typer.confirm(question):
        raise typer.Exit(ExitCode.APPROVAL_REQUIRED)


def _to_dict(data: Any) -> Any:
    if hasattr(data, "model_dump"):
        return data.model_dump()
    if isinstance(data, dict):
        return {key: _to_dict(value) for key, value in data.items()}
    if isinstance(data, list):
        return [_to_dict(x) for x in data]
    if hasattr(data, "__dataclass_fields__"):
        import dataclasses

        return dataclasses.asdict(data)
    return data
