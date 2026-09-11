from features.compute import RawTick
from scripts.export_evaluation_ticks import SourcedTick, select_canonical_ticks


INTERVAL = 7_200_000
CUTOVER = 10 * INTERVAL + INTERVAL // 2


def _row(timestamp: int, source: str, price: float = 100.0) -> SourcedTick:
    return SourcedTick(
        RawTick("TEST", price, price - 1, 10, 10, 1, 1, timestamp),
        source,
    )


def test_source_policy_excludes_live_before_and_coflnet_after_cutover() -> None:
    rows = [
        _row(10 * INTERVAL, "coflnet", 100.0),
        _row(10 * INTERVAL, "hypixel_live", 200.0),
        _row(12 * INTERVAL, "coflnet", 300.0),
    ]

    selected = select_canonical_ticks(rows, 0, 20 * INTERVAL, CUTOVER, INTERVAL)

    assert [(row.timestamp, row.buy_price) for row in selected] == [
        (10 * INTERVAL, 100.0)
    ]


def test_live_ticks_are_downsampled_to_completed_bins_after_cutover() -> None:
    rows = [
        _row(CUTOVER + 1, "hypixel_live", 100.0),
        _row(12 * INTERVAL + 1, "hypixel_live", 101.0),
        _row(13 * INTERVAL - 1, "hypixel_live", 102.0),
    ]

    selected = select_canonical_ticks(rows, 0, 20 * INTERVAL, CUTOVER, INTERVAL)

    assert [(row.timestamp, row.buy_price) for row in selected] == [
        (13 * INTERVAL, 102.0)
    ]


def test_unknown_sources_are_not_exported() -> None:
    selected = select_canonical_ticks(
        [_row(INTERVAL, "mystery")],
        0,
        2 * INTERVAL,
        CUTOVER,
        INTERVAL,
    )

    assert selected == []
