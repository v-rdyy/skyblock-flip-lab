from scripts.check_collection import ProductCoverage, assess_collection


DAY_MS = 86_400_000


def coverage(
    product_id="ITEM_A",
    gaps=0,
    largest_gap_ms=20_000,
    first_timestamp=1_000,
    last_timestamp=14 * DAY_MS + 1_000,
):
    return ProductCoverage(
        product_id=product_id,
        rows=60_000,
        first_timestamp=first_timestamp,
        last_timestamp=last_timestamp,
        gaps_over_limit=gaps,
        largest_gap_ms=largest_gap_ms,
    )


def test_collection_is_ready_only_when_all_guards_pass():
    now_ms = 14 * DAY_MS + 30_000

    failures = assess_collection(
        {"ITEM_A": coverage()},
        {"ITEM_A"},
        start_timestamp_ms=0,
        now_timestamp_ms=now_ms,
        minimum_days=14,
        max_gap_ms=60_000,
        max_staleness_ms=120_000,
    )

    assert failures == []


def test_collection_reports_duration_missing_items_gaps_and_staleness():
    now_ms = 14 * DAY_MS + 500_000

    failures = assess_collection(
        {
            "ITEM_A": coverage(
                gaps=2,
                largest_gap_ms=300_000,
                first_timestamp=DAY_MS + 70_000,
            )
        },
        {"ITEM_A", "ITEM_B"},
        start_timestamp_ms=DAY_MS,
        now_timestamp_ms=now_ms,
        minimum_days=14,
        max_gap_ms=60_000,
        max_staleness_ms=120_000,
    )

    assert any("duration" in failure for failure in failures)
    assert any("ITEM_A: first tick" in failure for failure in failures)
    assert any("ITEM_A: newest tick" in failure for failure in failures)
    assert any("ITEM_A: 2 gaps" in failure for failure in failures)
    assert any("ITEM_B: no rows" in failure for failure in failures)
