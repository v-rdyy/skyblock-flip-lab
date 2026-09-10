import json

import pytest

from features.raw_archiver import (
    RawArchiverConfig,
    RedisRawTickArchiver,
    load_product_ids,
)
from features.tests.test_consumer import make_tick, stream_fields_for


class RecordingWriter:
    def __init__(self):
        self.ticks = []

    def write_ticks(self, ticks):
        batch = list(ticks)
        self.ticks.extend(batch)
        return len(batch)


class RecordingRedis:
    def __init__(self):
        self.acknowledged = []

    def xack(self, _stream, _group, *message_ids):
        self.acknowledged.extend(message_ids)


class RecoveryRedis(RecordingRedis):
    def __init__(self, messages):
        super().__init__()
        self.messages = messages
        self.claimed = False

    def xautoclaim(self, **_kwargs):
        if self.claimed:
            return "0-0", [], []
        self.claimed = True
        return "0-0", self.messages, []


def make_config():
    return RawArchiverConfig(
        redis_url="redis://unused",
        postgres_dsn="postgresql://unused",
        product_ids=frozenset({"ITEM_A"}),
    )


def test_load_product_ids_requires_unique_nonempty_strings(tmp_path):
    path = tmp_path / "products.json"
    path.write_text(json.dumps(["ITEM_A", "ITEM_B"]))
    assert load_product_ids(path) == frozenset({"ITEM_A", "ITEM_B"})

    path.write_text(json.dumps(["ITEM_A", "ITEM_A"]))
    with pytest.raises(ValueError, match="duplicate"):
        load_product_ids(path)


def test_archiver_filters_working_set_and_acks_after_write():
    writer = RecordingWriter()
    redis = RecordingRedis()
    archiver = RedisRawTickArchiver(make_config(), writer)

    written = archiver._process_messages(
        redis,
        [
            ("1-0", stream_fields_for(make_tick(1, product_id="ITEM_A"))),
            ("2-0", stream_fields_for(make_tick(2, product_id="ITEM_B"))),
        ],
    )

    assert written == 1
    assert writer.ticks == [make_tick(1, product_id="ITEM_A")]
    assert redis.acknowledged == ["1-0", "2-0"]


def test_archiver_coalesces_a_short_snapshot_burst():
    class BurstRedis:
        def __init__(self):
            self.responses = [
                [("stream:bazaar", [("2-0", stream_fields_for(make_tick(2)))])],
                [],
            ]

        def xreadgroup(self, **_kwargs):
            return self.responses.pop(0)

    archiver = RedisRawTickArchiver(make_config(), RecordingWriter())
    first = [("stream:bazaar", [("1-0", stream_fields_for(make_tick(1)))])]

    messages = archiver._coalesce_messages(BurstRedis(), first)

    assert [message_id for message_id, _fields in messages] == ["1-0", "2-0"]


def test_archiver_does_not_ack_when_database_write_fails():
    class FailingWriter(RecordingWriter):
        def write_ticks(self, ticks):
            raise RuntimeError("database unavailable")

    redis = RecordingRedis()
    archiver = RedisRawTickArchiver(make_config(), FailingWriter())

    with pytest.raises(RuntimeError, match="database unavailable"):
        archiver._process_messages(
            redis,
            [("1-0", stream_fields_for(make_tick(1, product_id="ITEM_A")))],
        )

    assert redis.acknowledged == []


def test_archiver_recovers_unacknowledged_ticks_after_restart():
    writer = RecordingWriter()
    redis = RecoveryRedis(
        [("1-0", stream_fields_for(make_tick(1, product_id="ITEM_A")))]
    )
    archiver = RedisRawTickArchiver(make_config(), writer)

    archiver._recover_pending(redis)

    assert writer.ticks == [make_tick(1, product_id="ITEM_A")]
    assert redis.acknowledged == ["1-0"]
