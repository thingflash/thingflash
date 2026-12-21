<p align="center"><img src="https://raw.githubusercontent.com/thingflash/thingflash/main/images/banner1.png" alt="ThingFlash" width="820"></p>

<h1 align="center">ThingFlash</h1>

<p align="center">
  <a href="https://pypi.org/project/thingflash/"><img src="https://img.shields.io/pypi/v/thingflash" alt="PyPI version"></a>
  <a href="https://pypi.org/project/thingflash/"><img src="https://img.shields.io/pypi/pyversions/thingflash" alt="Python versions"></a>
  <a href="https://github.com/<user>/<repo>/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0"></a>
</p>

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

[Apache 2.0](LICENSE)
