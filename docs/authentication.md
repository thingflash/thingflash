# Authentication

ThingFlash signs you in to AWS with your **console credentials** through `aws login`.
You get short-lived credentials that refresh automatically, and no access keys are
stored on your machine. Access keys still work as a fallback.

## Quick version

```bash
thingflash init     # signs you in and sets up permissions, as part of the wizard
thingflash login    # sign in again later, e.g. when your session expired
thingflash doctor   # shows how you are signed in, and checks permissions
```

On a server without a browser (an SSH session, or Linux without a display),
ThingFlash prints a link. Open it on your phone or laptop, sign in, and paste the
code it shows back into the terminal.

## How ThingFlash finds credentials

`thingflash init` uses the first of these that works. Each one is checked with
`sts:GetCallerIdentity`:

1. **Credentials that already work.** This covers environment variables, a profile
   in `~/.aws`, an SSO or `aws login` session, and an EC2, ECS or container role.
   On an EC2 instance with an instance role, ThingFlash uses the role and skips
   sign-in.
2. **`aws login`.** This is the preferred option for people.
3. **Access keys** that you paste at the prompt. This is a fallback for CI, or when
   you have no second device to sign in with.

The other commands (`plan`, `apply`, and so on) use the standard AWS credential
chain for the manifest's `aws.profile`.

## `thingflash login`

```bash
thingflash login [--profile NAME] [--region REGION] [--remote | --no-remote]
```

- It runs `aws login --profile <profile> --region <region>` in your terminal, then
  checks the result and prints your identity, account and region.
- `--remote` is added automatically when there is no local browser: `SSH_CONNECTION`
  or `SSH_TTY` is set, or the machine runs Linux without `DISPLAY` or
  `WAYLAND_DISPLAY`. Use `--remote` or `--no-remote` to override this.
- The profile and region default to the ones in `thingflash.yaml`, then to
  `AWS_PROFILE` and `AWS_REGION`, then to `default` and `us-east-1`.
- For a profile set up for IAM Identity Center (SSO), it runs `aws sso login` instead.
- `aws login` will not sign in to a profile that already holds access keys. In that
  case ThingFlash signs in to a separate profile and leaves the keys untouched:
  `thingflash` next to `default`, or `<profile>-login` next to any other profile.
  If `thingflash.yaml` in the current folder uses the old profile, ThingFlash
  switches it to the new one (it asks first, unless you pass `--yes`).

### Requirements

- **AWS CLI 2.32.0 or newer.** If the CLI is missing or older, ThingFlash offers to
  install it and shows the exact commands first:
  - **Linux** (x86_64 and aarch64): ThingFlash installs the official v2 bundle for
    your user only, without sudo:
    `./aws/install -i ~/.local/aws-cli -b ~/.local/bin --update`. If `~/.local/bin` is
    not on your `PATH`, ThingFlash still works. To run `aws` yourself, log in again or
    add `export PATH="$HOME/.local/bin:$PATH"` to your shell profile.
  - **macOS**: `brew install awscli`, or the official `.pkg` installer.
- **IAM users** need the AWS managed policy `SignInLocalDevelopmentAccess`. The root
  user needs nothing extra, but don't use root for daily work. If the policy is
  missing, `thingflash login` says so, and an administrator can attach it:

  ```bash
  aws iam attach-user-policy --user-name <user> \
    --policy-arn arn:aws:iam::aws:policy/SignInLocalDevelopmentAccess
  ```

  The ThingFlash bootstrap stack (below) attaches this policy for you.

### Sessions and refresh

ThingFlash uses boto3's "login with console credentials" support, so you need
`boto3[crt]` 1.41.0 or newer, which is installed together with ThingFlash. The
credentials last about 15 minutes and refresh on their own. If that support is
unavailable for some reason, ThingFlash asks the AWS CLI for credentials
(`aws configure export-credentials`) instead.

When the session can no longer be refreshed, every command prints one line:

```
AWS session expired — run `thingflash login`.
```

## Permissions

After you sign in, `init` checks ThingFlash's permissions. It makes a few cheap,
read-only calls that the ThingFlash policy allows, such as `iot:DescribeEndpoint`
and `iot:ListTopicRules`. It doesn't need `iam:SimulatePrincipalPolicy`.

- **The permissions are already in place:** there is nothing to do.
- **Root user:** everything is allowed. ThingFlash warns you and continues.
- **Your identity can change IAM:** ThingFlash names the IAM user or role it will
  change and asks once. Then it creates and attaches the `ThingFlashDeploy` policy,
  the same as `thingflash doctor --fix`.
- **Otherwise:** ThingFlash prints a pre-filled CloudFormation quick-create link for
  an administrator to open. The link names the stack `thingflash-<principal>` and
  fills in `PrincipalType` and `PrincipalName`.

While you wait, ThingFlash checks again every 5 seconds for up to 10 minutes. Press
Ctrl+C to stop waiting, and finish later with `thingflash doctor`.

The bootstrap template (`thingflash permissions --template`) attaches the ThingFlash
policy to one IAM user or role. For IAM users it also adds
`SignInLocalDevelopmentAccess`, unless you set its `AllowConsoleSignIn` parameter to
`false`. The link is shown only when the hosted copy of the template matches the copy
built into your ThingFlash version. If they don't match, ThingFlash explains how to
upload the template yourself.

## Access keys (fallback)

When `init` asks `How do you want to continue? [keys/skip]`, type `keys`, or paste
the access key ID directly (`AKIA…` or `ASIA…`). The secret is read without
echoing it. Temporary `ASIA…` keys also ask for a session token. The keys are saved
by the same rules as `aws configure`, in `~/.aws/credentials` and `~/.aws/config`
with file mode 0600.

`thingflash doctor` warns when you use long-lived access keys
(`consider thingflash login`).

## `thingflash doctor`

The `aws-auth` check shows how you are signed in: login session, SSO, access keys,
instance or container role, or environment variables. It also shows the region. It
warns about long-lived access keys and the root user.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `AWS session expired — run thingflash login.` | Run `thingflash login`. |
| The sign-in is refused, or the browser shows an access error | Your IAM user needs `SignInLocalDevelopmentAccess` (see above). |
| The profile still uses access keys after you signed in | Keys in `~/.aws/credentials` take priority over the login session for the same profile. Remove them, or use another `--profile`. |
| `Profile 'default' is already configured with Access Key credentials` | Fixed in 0.2.2: ThingFlash signs in to a separate `thingflash` profile. On 0.2.1, run `thingflash login --profile thingflash` and set `profile: thingflash` in `thingflash.yaml`. |
| `aws: command not found` after the install | Add `~/.local/bin` to `PATH` (see above). ThingFlash finds the CLI anyway. |

## Publishing the bootstrap template (maintainers)

The quick-create link points to
`https://<TEMPLATE_BUCKET>.s3.amazonaws.com/bootstrap/<version>/bootstrap.yaml`. The
bucket name is `TEMPLATE_BUCKET` in `src/thingflash/aws/bootstrap.py`. Each `v*` tag
runs `.github/workflows/bootstrap-template.yml`, which checks the template, validates
it with CloudFormation, and uploads it. It never overwrites a published version with
different content.

One-time setup:

1. **Bucket.** Run `scripts/publish-bootstrap-template.sh` with admin credentials. It
   creates the bucket, turns on versioning, and allows public `s3:GetObject` on
   `bootstrap/*` only.
2. **GitHub OIDC.** Add the identity provider `token.actions.githubusercontent.com`
   (audience `sts.amazonaws.com`) in IAM.
3. **Role.** Create a role that trusts that provider for
   `repo:thingflash/thingflash:ref:refs/tags/v*`, with `s3:PutObject` and
   `s3:GetObject` on `arn:aws:s3:::<bucket>/bootstrap/*`, and
   `cloudformation:ValidateTemplate`.
4. **Repository variable.** Set `BOOTSTRAP_PUBLISH_ROLE_ARN` to the role's ARN.
