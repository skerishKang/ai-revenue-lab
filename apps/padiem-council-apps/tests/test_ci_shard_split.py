"""The council CI shard splitter covers every test file exactly once."""

from __future__ import annotations

from pathlib import Path

import pytest

import ci_shard_tests as shards


def test_real_tests_are_split_exactly_once_across_all_shards():
    files = shards.discover()
    buckets, loads = shards.plan(files, 3)

    assert len(buckets) == 3
    assert all(buckets)
    assert len(loads) == 3
    flat = [path for bucket in buckets for path in bucket]
    assert len(flat) == len(files)
    assert len({path.name for path in flat}) == len(flat)
    assert sorted(path.name for path in flat) == sorted(path.name for path in files)
    assert any(path.resolve() == Path(__file__).resolve() for path in flat)


def test_new_test_file_joins_a_shard_without_a_weight_entry(tmp_path):
    for name in ("test_old_a.py", "test_old_b.py", "test_old_c.py", "test_brand_new.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    assert "test_brand_new.py" not in shards.WEIGHTS

    files = shards.discover(tmp_path)
    buckets, _ = shards.plan(files, 3)

    assert all(buckets)
    flat = [path.name for bucket in buckets for path in bucket]
    assert sorted(flat) == sorted(path.name for path in files)
    assert flat.count("test_brand_new.py") == 1


def test_measured_weights_place_heavy_files_and_keep_unlisted_files(tmp_path):
    for name in ("test_heavy.py", "test_light_a.py", "test_light_b.py", "test_new.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    weights = {"test_heavy.py": 100.0, "test_light_a.py": 1.0, "test_light_b.py": 1.0}

    files = shards.discover(tmp_path)
    buckets, _ = shards.plan(files, 3, weights=weights, default=1.0)

    assert all(buckets)
    flat = [path.name for bucket in buckets for path in bucket]
    assert sorted(flat) == sorted(path.name for path in files)
    assert flat.count("test_new.py") == 1


def test_empty_shard_is_rejected(tmp_path):
    (tmp_path / "test_only.py").write_text("", encoding="utf-8")

    with pytest.raises(shards.ShardError, match="COUNCIL_SHARD_EMPTY"):
        shards.plan(shards.discover(tmp_path), 3)


def test_no_test_files_is_rejected(tmp_path):
    with pytest.raises(shards.ShardError, match="COUNCIL_SHARD_NO_TEST_FILES"):
        shards.discover(tmp_path)
