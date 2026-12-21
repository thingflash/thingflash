from thingflash.aws import permissions, probe


def test_policy_document_covers_all_required_actions() -> None:
    document = permissions.build_policy_document()
    assert document["Version"] == "2012-10-17"
    granted = {action for statement in document["Statement"] for action in statement["Action"]}
    assert granted == set(permissions.REQUIRED_ACTIONS)


def test_policy_document_no_longer_needs_policy_simulation() -> None:
    document = permissions.build_policy_document()
    granted = {a for s in document["Statement"] for a in s["Action"]}
    assert "iam:SimulatePrincipalPolicy" not in granted


def test_policy_document_has_one_statement_per_group() -> None:
    document = permissions.build_policy_document()
    statements = document["Statement"]
    assert len(statements) == len(permissions.ACTION_GROUPS)
    for statement in statements:
        assert statement["Effect"] == "Allow"
        assert statement["Resource"] == "*"
        assert statement["Sid"]


def test_every_probe_is_granted_by_the_policy() -> None:
    """Probes must only use actions the ThingFlash policy grants, or they never pass."""
    assert {p.action for p in probe.PROBES} <= set(permissions.REQUIRED_ACTIONS)
