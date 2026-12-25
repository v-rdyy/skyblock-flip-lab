import gzip
import json

from scripts.coverage_48h import PERIOD, WINDOW, summarize
from flip_lab.replay import DEFAULT_POLICY
from scripts.coverage_48h import MAX_GAP, MAX_AGE


def poll(i, status="saved", age=6000, lag=1000):
    t = 1_800_000_000_000 + i * PERIOD
    return dict(started_ms=t, completed_ms=t+lag+100, status=status,
                source_ms=t+lag-age, receipt_ms=t+lag, products=20)


def test_fixed_48h_does_not_shrink_to_last_success_or_extend_past_end():
    start = poll(0)["started_ms"]
    report = summarize([poll(0), poll(1), poll(2880)], start+WINDOW+50_000)
    assert report["closed_slots"] == 2880 and report["complete"]
    assert report["starts"] == report["fresh_slots"] == 2
    assert report["unknown_ms"] == 1000 and report["fresh_ms"] == 174_000
    assert report["open_gap"] and report["stale_ms"] == WINDOW-175_000


def test_continuous_late_errors_duplicates_and_gaps():
    data = [poll(0), poll(1, "duplicate"), poll(2, "throttled"), poll(3), poll(4, "error")]
    report = summarize(data, data[0]["started_ms"]+5*PERIOD)
    assert report["completed_slots"] == 5 and report["fresh_slots"] == 2
    assert report["stale_ms"] == 71_000 and report["unknown_ms"] == 1000
    assert len(report["gaps"]) == 1 and report["gaps"][0]["receipt_ms"] == 180_000
    assert not report["complete"] and report["open_gap"]


def test_complete_fixture_with_jitter_and_boundary():
    data = [poll(i, lag=2000 if i%2 else 1000) for i in range(2880)]
    report = summarize(data, data[0]["started_ms"]+WINDOW)
    assert report["fresh_slots"] == 2880 and report["stale_ms"] == 0
    assert report["max_source_step_ms"] == 61_000 and not report["gaps"]
    assert MAX_GAP == DEFAULT_POLICY["max_gap_ms"] == 90_000
    assert MAX_AGE == DEFAULT_POLICY["max_quote_age_ms"] == 120_000


def test_bad_gzip_missing_file_and_unfinished_poll(tmp_path):
    records = [poll(i) for i in range(4)]
    first = records[0]
    records[-1].update(status="started", completed_ms=None)
    path = tmp_path / f"{first['source_ms']}.json.gz"
    with gzip.open(path, "wt") as f:
        json.dump(dict(source="hypixel_bazaar_v2", received_at_ms=first["receipt_ms"],
                       payload=dict(lastUpdated=first["source_ms"], success=True,
                                    products={str(k): {} for k in range(20)})), f)
    (tmp_path / f"{records[1]['source_ms']}.json.gz").write_bytes(b"bad data")
    report = summarize(records, first["started_ms"]+4*PERIOD, tmp_path, True)
    assert report["fresh_slots"] == 1 and len(report["bad_files"]) == 2
    assert report["unfinished"] == 1


def test_all_attempts_failed_is_unknown():
    r = poll(0, "error")
    report = summarize([r], r["started_ms"]+PERIOD)
    assert report["fresh_ms"] == report["stale_ms"] == 0
    assert report["unknown_ms"] == PERIOD and report["p95_age_ms"] is None
