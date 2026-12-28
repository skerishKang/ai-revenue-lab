"""Temporary probe: one failing shard must fail council-apps-contracts."""


def test_intentional_failure_for_aggregate_check():
    assert 1 == 2, "temporary failure to verify the aggregate result check"
