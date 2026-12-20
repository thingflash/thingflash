from __future__ import annotations

IOT_ACTIONS = [
    # thing types, groups, policy (`apply` / `destroy`)
    "iot:CreateThingType",
    "iot:DescribeThingType",
    "iot:DeprecateThingType",
    "iot:DeleteThingType",
    "iot:CreateThingGroup",
    "iot:DescribeThingGroup",
    "iot:DeleteThingGroup",
    "iot:CreatePolicy",
    "iot:GetPolicy",
    "iot:CreatePolicyVersion",
    "iot:ListPolicyVersions",
    "iot:DeletePolicyVersion",
    "iot:DeletePolicy",
    "iot:ListTargetsForPolicy",
    "iot:TagResource",
    "iot:ListTopicRules",
    # devices (`things create` / `things delete`)
    "iot:CreateThing",
    "iot:DescribeThing",
    "iot:DeleteThing",
    "iot:AddThingToThingGroup",
    "iot:RemoveThingFromThingGroup",
    "iot:CreateKeysAndCertificate",
    "iot:DescribeCertificate",
    "iot:UpdateCertificate",
    "iot:DeleteCertificate",
    "iot:AttachPolicy",
    "iot:DetachPolicy",
    "iot:ListAttachedPolicies",
    "iot:AttachThingPrincipal",
    "iot:DetachThingPrincipal",
    "iot:ListPrincipalThings",
    "iot:DescribeEndpoint",
    # `mqtt test` sends one command to the device's own topic
    "iot:Publish",
]

IAM_ROLE_ACTIONS = [
    "iam:CreateRole",
    "iam:GetRole",
    "iam:PassRole",
    "iam:AttachRolePolicy",
    "iam:PutRolePolicy",
]

STORAGE_ACTIONS = [
    "s3:CreateBucket",
    "s3:PutObject",
    "dynamodb:CreateTable",
]

CLOUDFORMATION_ACTIONS = [
    "cloudformation:CreateStack",
    "cloudformation:DescribeStacks",
]

ACTION_GROUPS: dict[str, list[str]] = {
    "iot": IOT_ACTIONS,
    "iam-roles": IAM_ROLE_ACTIONS,
    "storage": STORAGE_ACTIONS,
    "cloudformation": CLOUDFORMATION_ACTIONS,
}

REQUIRED_ACTIONS: list[str] = [action for actions in ACTION_GROUPS.values() for action in actions]

DIAGNOSTICS_ACTIONS = ["iam:SimulatePrincipalPolicy"]
POLICY_NAME = "ThingFlashDeploy"
_SID_BY_GROUP: dict[str, str] = {
    "iot": "ThingFlashIoT",
    "iam-roles": "ThingFlashIamRoles",
    "storage": "ThingFlashStorage",
    "cloudformation": "ThingFlashCloudFormation",
}


def build_policy_document() -> dict[str, object]:
    statements: list[dict[str, object]] = [
        {
            "Sid": _SID_BY_GROUP[group],
            "Effect": "Allow",
            "Action": list(actions),
            "Resource": "*",
        }
        for group, actions in ACTION_GROUPS.items()
    ]
    statements.append(
        {
            "Sid": "ThingFlashDiagnostics",
            "Effect": "Allow",
            "Action": list(DIAGNOSTICS_ACTIONS),
            "Resource": "*",
        }
    )
    return {"Version": "2012-10-17", "Statement": statements}
