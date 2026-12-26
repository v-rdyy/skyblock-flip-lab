import pytest
from flip_lab.replay import binary_path
from scripts.compare_48h import compare, first_window, metrics, WINDOW, PERIOD, MIN_SLOTS, MODES

START = 1_800_000_000_000


def test_gate_ignores_duplicates_and_refuses_early_results():
    rows = [dict(started_ms=START+i*PERIOD, completed_ms=START+i*PERIOD+500, status="saved")
            for i in range(MIN_SLOTS)]
    assert first_window(rows, START+WINDOW-1) is None
    assert first_window(rows, START+WINDOW)[0] == START
    rows[1]["status"] = "duplicate"
    assert first_window(rows, START+WINDOW) is None


def books():
    return [dict(source_at_ms=START+i*PERIOD-1000, available_at_ms=START+i*PERIOD,
                 quick={"ask": 105.0, "bid": 100.0}, bids=[dict(price_millis=100000,quantity=3)],
                 asks=[dict(price_millis=105000,quantity=3)]) for i in range(66)]


@pytest.mark.skipif(not binary_path().is_file(), reason="requires Rust replay")
def test_paired_status_excludes_missing_close_for_every_arm():
    sample = books()
    one = compare("TEST", START, sample)
    assert one["complete"] and one["entry_ms"] == START + 5*PERIOD
    other = compare("TEST", START, sample[:-1])
    assert not other["complete"] and other["reason"]=="missing_close_book"
    totals = metrics([one,other])
    assert set(totals)==set(MODES) and all(m["n"]==1 for m in totals.values())
    assert totals["v1"]["booked_coins"] == pytest.approx(3.6875)
    assert totals["queue"]["round_trip_rate"]==0
    assert totals["quote_crossing"]["buy_rate"]==0
    assert totals["naive"]["buy_rate"]==1


@pytest.mark.skipif(not binary_path().is_file(), reason="requires Rust replay")
def test_failed_sale_visible_and_forced_close_not_counted_as_passive():
    sample = books()
    for b in sample[6:]:
        b["asks"][0]["price_millis"]=100000
        b["bids"][0]["price_millis"]=99000
    for b in sample[7:]:
        b["quick"]["ask"]=104.0
    totals = metrics([compare("TEST", START, sample)])
    assert totals["v1"]["leftover"]==1 and totals["v1"]["booked_coins"]==0
    assert totals["v1"]["cash_coins"]==-100
    assert totals["quote_crossing"]["forced"]==1
    assert totals["quote_crossing"]["round_trip_rate"]==0
    assert totals["quote_crossing"]["leftover"]==0
