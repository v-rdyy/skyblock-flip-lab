# Coflnet backfill data-quality report

Generated from the versioned source policy in `data/data_sources.json` on
2026-09-10. The machine-readable full report is generated locally at
`artifacts/backfill/coflnet_quality.json`.

## Import summary

- Source: Coflnet/SkyCofl public Bazaar history API
- Historical window: 2026-06-12 00:00:00 UTC (inclusive) to
  2026-09-09 23:00:21.002 UTC (exclusive)
- Imported rows: 19,118 across all 20 selected products
- Actual first/last observations: 2026-06-12 02:00:00 UTC and
  2026-09-09 22:00:00 UTC
- Median interval: two hours for every product
- Idempotency check: a second import inserted 0 of 19,118 attempted rows

## Findings

The source is usable only with explicit qualifications; it is not a clean
extension of the project's native 20-second feed.

1. The unauthenticated endpoint returned two-hour aggregate observations for
   the requested history. The authenticated detailed export returned HTTP 401
   without a Coflnet Premium token. The historical experiment therefore uses
   a fixed two-hour cadence, including downsampled live ticks after cutover.
2. All 19,118 timestamps lacked an explicit timezone suffix. They were parsed
   as UTC, matching Coflnet's API examples and UTC-aligned two-hour boundaries.
3. The endpoint omits buy/sell order counts. Imported rows use zero only as a
   storage sentinel and are marked `order_counts_observed = false`; order counts
   are not among the seven baseline model features.
4. Three malformed source rows were rejected because one side's price/volume
   fields was null: `ENCHANTED_WHEAT` at 2026-07-10 04:00 UTC,
   `CRYSTAL_FRAGMENT` at 2026-07-30 04:00 UTC, and `COMPOST` at
   2026-08-18 22:00 UTC.
5. There were 739 product-level gaps above three hours. The largest common gap
   was 146 hours, from 2026-08-20 22:00 UTC to 2026-08-27 00:00 UTC. Feature
   labels/windows and simulated trades must not cross these gaps.
6. In the first 24 hours after cutover, 180 of 220 Coflnet observations matched
   a local live tick within five minutes. The other 40 fell inside local
   collection outages. Across products, the median of median price errors was
   0.00082%; most volumes matched exactly. `KISMET_FEATHER` (2.53%) and
   `SUMMONING_EYE` (1.19%) exceeded 1% median price error. Individual maximum
   errors reached 19.58%, so overlap agreement is not uniformly tight.

## Evaluation decision

The backfill is accepted for a qualified, fixed-cadence research experiment,
not as native raw-tick equivalence. Step 2 must use the same two-hour sampling
rule for historical and live rows, purge/skip gap-contaminated labels, split
backtests at gaps, and describe the result as a long-history aggregate-bar
experiment. It must not compare its five-tick horizon directly to the original
approximately 100-second model horizon as though only row count changed.
