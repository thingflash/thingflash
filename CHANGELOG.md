# Changelog

All notable changes to this project are documented in this file.

## [0.2.0] - 2026-12-21

### Added

- `thingflash doctor` command that checks AWS credentials, region, and permissions.
- `thingflash permissions` command that prints the least-privilege IAM policy
  ThingFlash needs, together with the commands to create and attach it.
- `thingflash doctor --fix` flag that creates and attaches that policy for you
  when the caller has IAM write access.
- `thingflash init` is now a guided setup for a new computer. It checks terminal
  tools (Python, AWS CLI v2, git) and can install them with Homebrew. It saves AWS
  access keys to `~/.aws` or starts `aws configure sso`, then checks permissions.
- When permissions are missing, `doctor` and `init` print a CloudFormation
  quick-create link that attaches the policy, offer to open it in the browser, and
  check again. The link is shown only if the hosted template matches the one built
  into the CLI. Otherwise ThingFlash explains how to upload the template by hand.
- `doctor` now also checks terminal tools, warns about root credentials, and handles
  IAM Identity Center (SSO) roles.
- `thingflash permissions --template` prints the bootstrap CloudFormation template.
- `doctor -o json` now includes `fixable` and `url` for each check.
- **Real AWS IoT.** `apply` creates the project's thing type, thing groups and device
  policy. `things create <name>` creates a thing and an active X.509 certificate, then
  downloads the certificate, private key, Amazon Root CA 1 and a `device.json` to
  `.thingflash/devices/<name>/`. `things delete` and `destroy` remove them again.
  `mqtt test <name>` connects as the device and checks device-to-cloud and
  cloud-to-device messages.
- **Project isolation.** Each project gets a unique `metadata.prefix`. Every resource
  name and every MQTT topic starts with it. Each device topic must contain
  `{thingName}` as a whole level. `apply` refuses if an existing topic rule could match
  a project topic.
- **Least-privilege device policy.** A device can connect only as its own thing, with
  a certificate attached to that thing. It can publish only to its own outbound topics
  and subscribe to and receive only its own inbound topics. Certificates are attached
  with `EXCLUSIVE_THING`.
- **Fail-closed ownership.** Local state is bound to the AWS account, region and prefix.
  ThingFlash adopts, updates or deletes a resource only when its creation-unique ID
  matches the one recorded when ThingFlash created it.

### Changed

- Requires boto3/botocore 1.35.63 or newer, the first release with exclusive
  certificate attachment. ThingFlash refuses to create devices with an older SDK.
- `thingflash permissions` and the bootstrap template (v2) list the IoT actions
  ThingFlash now uses.

## [0.0.1] - 2026-07-19

### Added

- `thingflash init` command that generates a starter `thingflash.yaml` manifest.
- Initial release: project skeleton, packaging, and the `thingflash` CLI entry point.
