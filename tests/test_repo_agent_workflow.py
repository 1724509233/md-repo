from server.services.proposals import STATUS_ORDER, StatusEnum


def test_status_enum_mirrors_status_order():
    # 派生钉：态变没同步枚举即红（根治手写枚举漂移）
    assert set(StatusEnum.__members__) == set(STATUS_ORDER)


def test_status_enum_values_are_state_names():
    assert StatusEnum.repo_pending.value == "repo_pending"
    assert StatusEnum.merged.value == "merged"
    assert StatusEnum.conflict.value == "conflict"
