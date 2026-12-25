# Phase 0 acceptance checks

## Local observations on 25 December 2026

The first five **new** polls starting at 07:50:54 UTC were distinct HTTP 200 responses with 2,263 products each. All five compressed files decompressed and matched their receipt time, source time and product count. Earlier ad hoc snapshots do not count toward this window. No long-run uptime claim follows from this short sample.

The first source intervals included 60.036 and 60.074 seconds. A strict cutoff of 60 seconds would have flagged both. The deployed threshold is greater than 90 seconds on either source or receipt time. The typical 120-second spacing across a missed poll is flagged. A stalled feed can be stale even with successful HTTP requests.

In 9,042 two-sided product observations across these five polls, the highest sell-summary price was below the lowest buy-summary price in every case. This is consistent with the [API example](https://api.hypixel.net/#tag/SkyBlock/paths/~1v2~1skyblock~1bazaar/get). A same-time in-game screenshot is still needed for direct verification. The API quick-status fields use weighted prices and may differ from the visible best levels.

## Recovery and accounting checks

- A second worker targeting the same directory failed to acquire the lock. A local test worker exited deliberately and the supervisor relaunched it after 15 seconds.
- Rust tests exercise simulated HTTP 429 backoff with both Retry-After formats, persisted restart deadlines, recovery, duplicate and late source times, and the gap boundary on each clock. No live throttle was induced.
- Python tests cover an entire synthetic 2,880-slot window, open outages through cutoff, throttling, missing or corrupted gzip, unsuccessful starts and partial windows. New and old archive formats load together.
- No Linux server was provisioned here. Verify the units on the target host using the [runbook](../../deploy/README.md). A local session cannot guarantee uninterrupted collection through sleep, logout or reboot.
