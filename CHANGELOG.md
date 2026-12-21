# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

## [0.2.2] - 2026-12-22

### Fixed

- `thingflash login` no longer fails when the profile already holds access keys
  (for example `default` on a server set up with keys). `aws login` refuses such a
  profile, so ThingFlash now signs in to a separate profile (`thingflash`, or
  `<profile>-login`), leaves the keys untouched, and points `thingflash.yaml` at
  the new profile.
- A failed `aws login` is no longer always blamed on a missing
  `SignInLocalDevelopmentAccess` policy; that hint now appears only when AWS
  reports it.

## [0.2.1] - 2026-12-22

### Added

- **Sign in without access keys.** `thingflash login` wraps `aws login` (AWS CLI
  2.32.0+), so ThingFlash uses short-lived console credentials that refresh
  automatically. On machines without a browser (SSH, or Linux without a display),
  `--remote` is added automatically and you open the sign-in link on another device.
  For SSO profiles, `thingflash login` runs `aws sso login`. If an IAM user lacks
  `SignInLocalDevelopmentAccess`, ThingFlash explains how to fix it.
- `thingflash init` finds credentials in this order: credentials that already work
  (environment, profile, SSO, login session, or an EC2/ECS role), then `aws login`,
  then access keys. Pasting an `AKIA…` or `ASIA…` key ID at the `[keys/skip]` prompt
  selects keys.
- ThingFlash offers to install or upgrade the AWS CLI. On Linux it installs the CLI
  for your user only, without sudo (`~/.local/aws-cli`, `~/.local/bin`). On macOS it
  suggests Homebrew or the official package. It shows the commands and asks first.
- After you sign in, `init` grants permissions automatically if your identity can
  change IAM. It asks once, naming the user or role. Otherwise it prints a
  pre-filled CloudFormation quick-create link.
- `thingflash doctor` has a new `aws-auth` check. It shows the sign-in method and
  region, and warns about long-lived access keys and the root user.
- A release workflow publishes the bootstrap template to
  `s3://<bucket>/bootstrap/<version>/bootstrap.yaml`.
- New guide: [docs/authentication.md](docs/authentication.md).

### Changed

- Requires `boto3[crt]` 1.41.0 or newer and `awscrt` 0.28.4 or newer, which
  `aws login` sessions need to refresh. If that support is unavailable,
  ThingFlash asks the AWS CLI for credentials (`aws configure export-credentials`).
- ThingFlash now checks permissions with read-only calls instead of
  `iam:SimulatePrincipalPolicy`. The ThingFlash policy no longer grants that
  action.
- The "Re-check permissions now? [Y/n]" prompt is gone. ThingFlash checks again
  every 5 seconds, for up to 10 minutes; press Ctrl+C to stop and finish later with
  `thingflash doctor`.
- Bootstrap template v3:
  - New `AllowConsoleSignIn` parameter. It defaults to true and attaches
    `SignInLocalDevelopmentAccess` to IAM users.
  - Quick-create stacks are named `thingflash-<principal>`.
  - The hosted template has one copy per release.
- An expired or invalid AWS session now prints one line:
  "AWS session expired — run `thingflash login`." There is no stack trace.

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
