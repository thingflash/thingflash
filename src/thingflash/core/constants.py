import re

# Doctor check statuses
OK = "ok"
WARN = "warn"
FAIL = "fail"

# Scaffold
MANIFEST_FILENAME = "thingflash.yaml"
STATE_DIRNAME = ".thingflash"
GITIGNORE_ENTRY = ".thingflash/"

DEFAULT_REGION = "us-east-1"
DEFAULT_THING_TYPE = "sensor"
DEFAULT_ENVIRONMENT = "development"
DEFAULT_PROFILE = "default"
ENVIRONMENTS = ("development", "staging", "production")

_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")
_REGION_RE = re.compile(r"^[a-z]{2}-[a-z]+-\d$")

_MANIFEST_TEMPLATE = """\
# thingflash.yaml — ThingFlash project manifest
# Docs: https://github.com/thingflash/thingflash/blob/main/docs/manifest-reference.md
apiVersion: thingflash.com/v1
kind: IoTProject

metadata:
  name: {name}
  environment: {environment}  # development | staging | production
  # Unique project prefix: every AWS resource name and MQTT topic starts with it,
  # so this project never touches other devices. Do not change after `apply`.
  prefix: {prefix}

aws:
  region: {region}
  profile: {profile}

fleet:
  thingType: {thing_type}
  groups:
    - default
  policies:
    mode: least-privilege   # secure default, explicit for the user

mqtt:
  # Every topic is put under the project prefix and must contain {{thingName}}
  # as a whole level, so each device only ever reaches its own topics.
  topics:
    telemetry: devices/{{thingName}}/telemetry
    status: devices/{{thingName}}/status
    commands: devices/{{thingName}}/commands
  # Keys the device subscribes to (cloud -> device); all others are publish-only.
  subscribe:
    - commands
"""

# State
APPLIED_FILENAME = "applied.json"
REGISTRY_FILENAME = "registry.json"
DEVICES_DIRNAME = "devices"

# Session
