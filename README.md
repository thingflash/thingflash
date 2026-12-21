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

You need Python 3.11+ and pipx. You don't need any AWS access keys: ThingFlash signs
you in with `aws login`, and `init` offers to install the AWS CLI if it is missing.

```bash
# From the project checkout
pipx install thingflash

# In an empty project folder
thingflash init
thingflash plan
```

`init` creates `thingflash.yaml` and signs you in to AWS with your console
credentials. On a server without a browser, you open the sign-in link on your phone
or laptop. Then `init` sets up ThingFlash's permissions, either directly or through a
pre-filled CloudFormation link for an administrator. Edit `thingflash.yaml` for your
project, then review the plan. Run `thingflash --help` to see all commands.

- `thingflash login` signs you in again, for example when your session has expired.
- `thingflash doctor` checks your tools, sign-in and permissions.
- Access keys still work as a fallback, for example in CI: paste them when `init`
  asks.

For details, see [Authentication](docs/authentication.md).

## Explore

[Examples](examples/) · [Documentation](docs/) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/thingflash/thingflash/issues)

## License

[Apache 2.0](LICENSE)
