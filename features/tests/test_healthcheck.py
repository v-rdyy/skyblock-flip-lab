import pytest

from features.healthcheck import mark_heartbeat


class RecordingRedis:
    def __init__(self):
        self.calls = []

    def set(self, key, value, ex):
        self.calls.append((key, value, ex))


def test_mark_heartbeat_sets_expiring_key():
    redis = RecordingRedis()

    mark_heartbeat(redis, "health:worker", 90)

    assert len(redis.calls) == 1
    assert redis.calls[0][0] == "health:worker"
    assert redis.calls[0][1].isdigit()
    assert redis.calls[0][2] == 90


def test_mark_heartbeat_requires_positive_ttl():
    with pytest.raises(ValueError, match="positive"):
        mark_heartbeat(RecordingRedis(), "health:worker", 0)
