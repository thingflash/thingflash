<p align="center"><img src="images/thingflash_banner.png" alt="ThingFlash" width="720"></p>

<h1 align="center">ThingFlash</h1>
<p align="center"><strong>A simpler path from devices to AWS IoT Core.</strong></p>
<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0"></a> <img src="https://img.shields.io/badge/status-early%20development-orange" alt="Early development"></p>

ThingFlash is an open-source CLI for defining AWS IoT projects in `thingflash.yaml`. It is designed to provision resources and connect devices such as ESP32s and Raspberry Pis through one workflow.

**Early development:** Review the target account, region, and plan before making AWS changes.

## Quick start

You need Python 3.11+, pipx, and a checkout of this project. AWS checks also need the AWS CLI and a configured profile.

```bash
# From the project checkout
pipx install thingflash

# In an empty project folder
thingflash init
thingflash doctor
thingflash validate
thingflash plan
```

`init` creates `thingflash.yaml` and guides setup. Edit the file for your project, then validate it and review the plan. Run `thingflash --help` to see all commands.

## Explore

[Examples](examples/) · [Documentation](docs/) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/thingflash/thingflash/issues)

## License

[Apache 2.0](LICENSE)>