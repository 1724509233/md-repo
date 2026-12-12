import pytest
from pydantic import ValidationError

from server.agent.tools.list_proposals import ListProposalsArgs
from server.services.proposals import STATUS_ORDER, StatusEnum


def test_status_enum_mirrors_status_order():
    # 派生钉：态变没同步枚举即红（根治手写枚举漂移）
    assert set(StatusEnum.__members__) == set(STATUS_ORDER)


def test_status_enum_values_are_state_names():
    assert StatusEnum.repo_pending.value == "repo_pending"
    assert StatusEnum.merged.value == "merged"
    assert StatusEnum.conflict.value == "conflict"


def test_list_proposals_status_coerces_to_enum():
    args = ListProposalsArgs(status="repo_pending")
    assert args.status.value == "repo_pending"  # coerce 成 StatusEnum


def test_list_proposals_rejects_invalid_status():
    # Review Focus #1：非法 status → 校验错（非静默空）
    with pytest.raises(ValidationError):
        ListProposalsArgs(status="not_a_state")
