from __future__ import annotations

from pathlib import Path

import typer

from thingflash.cli import output
from thingflash.cli.common import ManifestOption, OutputFormat, OutputOption, YesOption
from thingflash.core import devices, executor, registry
from thingflash.core.manifest import load_manifest

app = typer.Typer(no_args_is_help=True)

GroupOption = typer.Option(
    [], "--group", "-g", help="Thing group from thingflash.yaml (repeatable). Default: first."
)


@app.command("list", help="List this project's devices.")
def list_things(out: OutputFormat = OutputOption) -> None:
    things = registry.list_things()
    output.render_things(things, out, table_columns=["name", "thing_name", "groups", "created_at"])


@app.command("create", help="Create a device in AWS and download its certificate.")
def create_thing(
    name: str = typer.Argument(..., help="Device name, e.g. sensor-01 (the prefix is added)."),
    group: list[str] = GroupOption,
    manifest_path: Path = ManifestOption,
    out: OutputFormat = OutputOption,
) -> None:
    manifest = load_manifest(manifest_path)
    target = executor.connect(manifest)
    if out == OutputFormat.table:
        output.render_target(target, manifest.prefix)
    info = devices.create_device(manifest, target, name, groups=group or None)
    output.render_device(info, out)


@app.command("show", help="Show a device's connection details and credential files.")
def show_thing(
    name: str = typer.Argument(..., help="Device name."),
    out: OutputFormat = OutputOption,
) -> None:
    thing = registry.get_thing(name)
    config = devices.load_device_config(name)
    if out == OutputFormat.json:
        output.render({"thing": thing, "config": config, "dir": thing.files_dir}, out)
        return
    output.render(thing, out)
    output.console.print(f"\nFiles in {thing.files_dir}/")
    output.render(config, out)


@app.command("delete", help="Delete a device: its certificate and thing in AWS.")
def delete_thing(
    name: str = typer.Argument(..., help="Device name."),
    keep_files: bool = typer.Option(False, "--keep-files", help="Keep the local cert files."),
    manifest_path: Path = ManifestOption,
    yes: bool = YesOption,
    out: OutputFormat = OutputOption,
) -> None:
    thing = registry.get_thing(name)
    manifest = load_manifest(manifest_path)
    target = executor.connect(manifest)
    if out == OutputFormat.table:
        output.render_target(target, manifest.prefix)
    output.confirm_or_exit(
        f"Delete device '{thing.thing_name}' and revoke its certificate in AWS?", yes=yes
    )
    devices.delete_device(manifest, target, name, keep_files=keep_files)
    output.success(f"Device '{thing.thing_name}' deleted.")
