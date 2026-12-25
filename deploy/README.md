# Phase 0 • Run one collector on Linux

Use a small Linux host with systemd, a synced UTC clock, outbound HTTPS and persistent storage. No inbound application port, database, game account or API key is needed. This is an independent research tool unaffiliated with Hypixel. No order placement runs here.

## Operating assumptions

- One worker fetches the [public Bazaar feed](https://api.hypixel.net/#tag/SkyBlock/paths/~1v2~1skyblock~1bazaar/get) for all products in one request. The [Hypixel API policy](https://developer.hypixel.net/policies/) allows more continuous polling of keyless endpoints, restricts automated collection at scale and expects respectful use. It gives no guaranteed Bazaar interval. We choose one request per 60 seconds, at most 1,440 per day versus 4,320 at 20 seconds. Use the local cache for every consumer. Do not run a second collector on another machine or alongside the old Docker ingestor. Recheck the policy before deployment.
- Poll starts are spaced 60 seconds apart. After errors including HTTP 429, the collector waits 120, 240, 480, 960 and then 1,800 seconds after completion, or longer if Retry-After requires it. Success resets the failure streak. Restart reads the last checkpoint and respects the next deadline. No catch-up burst after downtime. Requests time out after 20 seconds.
- A gap means **more than 90 seconds** on either source or receipt time between distinct increasing snapshots. That allows 30 seconds of jitter and flags a typical missed minute. It does not guarantee detection of every missing upstream update. The replay disables inferred flow across that gap. Independent freshness expires 120 seconds after the source timestamp. A duplicate never resets the clock. The historical 60-second cutoff applies only to the July sensitivity test.
- Gzip files retain the original payload and local receipt time. The first new file used 675,360 bytes, about 0.97 GB/day or 1.95 GB/48h at that size and cadence. The decompressed response was about 3.6 MB. Budget for bandwidth and changing sizes. Start with 15 GiB or more free after build, check disk daily, and plan off-host archival. Fetching pauses below 8 GiB free. Nothing here deletes data.

## Transfer and install

From the local clone, export committed source only. Replace HOST with the server address. The project branch is local, so cloning the old repository will omit these changes.

```sh
git archive --format=tar.gz -o /tmp/flip-phase0.tar.gz HEAD ingest deploy scripts/coverage_48h.py
scp /tmp/flip-phase0.tar.gz HOST:
```

On a Debian or Ubuntu host, use an unprivileged login with sudo. Install current stable Rust with Cargo in that login if missing, following [Rust's installer guide](https://www.rust-lang.org/tools/install). Use Python 3.10 or newer. The report uses only its standard library.

```sh
sudo apt-get update
sudo apt-get install -y build-essential ca-certificates python3
timedatectl status
df -h /var/lib
mkdir -p ~/flip-phase0
tar xzf ~/flip-phase0.tar.gz -C ~/flip-phase0
cd ~/flip-phase0
cargo build -j 1 --release --locked --manifest-path ingest/Cargo.toml --bin flip-capture
id fliplab >/dev/null 2>&1 || sudo useradd --system --user-group --home-dir /var/lib/flip-lab --shell /usr/sbin/nologin fliplab
sudo install -m 0755 ingest/target/release/flip-capture /usr/local/bin/flip-capture
sudo install -D -m 0644 scripts/coverage_48h.py /usr/local/lib/flip-lab/coverage_48h.py
sudo install -m 0644 deploy/flip-*.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/flip-{capture,coverage}.service
sudo systemctl daemon-reload
```

Before starting Linux, stop the local collector. For a foreground run, use Ctrl+C. For the supplied Mac supervisor, from the clone root, verify the process and stop that supervisor. Verify the archive lock is released. Keep both hosts' data separate. The first Linux poll begins a new coverage window.

```sh
pid=$(cat artifacts/flip-lab/live/supervisor.pid)
ps -p "$pid" -o command=
# After confirming this is deploy/run-local.sh
kill -TERM "$pid"
lsof artifacts/flip-lab/live/.collector.lock
```

Start and check on Linux. Both units run as the fliplab account. The collector restarts on failure and boot. The reporter refreshes each minute until 48 hours elapse, checks the files and exits successfully. Its exit leaves the collector running.

```sh
sudo systemctl enable --now flip-capture.service flip-coverage.service
sudo systemctl status flip-capture.service flip-coverage.service --no-pager
sudo journalctl -u flip-capture -n 10 --no-pager
sudo cat /var/lib/flip-lab/reports/coverage-48h.md
```

Look for increasing source timestamps and successful polls. If throttled, leave the backoff in place. Investigate repeated failures, clock skew, low disk and gaps via the journal. To stop both services and disable startup, run `sudo systemctl disable --now flip-coverage flip-capture`.

## Coverage and handoff

Poll records in `live/polls/<start_ms>.json` first record an attempt, then its outcome, source and receipt timestamps, status, HTTP code, product count, gap indicators, age beyond the freshness limit, failure streak and next deadline. An unfinished record exposes interruptions. A process lock protects one archive. Reports use these records, excluding legacy unlogged snapshots. Keep all poll logs and snapshots in place through verification.

The first poll fixes the start. The denominator includes every elapsed minute through 48 hours, even during outages. An interim report omits the current partial slot from percentages. File checks switch from existence to full gzip and envelope verification at 48 hours. Each distinct, valid snapshot contributes fresh time only after receipt and until source time + 120 seconds. Startup without a snapshot is unknown. Gaps and stale time can differ. This is feed-level coverage, not evidence that every product's quotes were usable.

For an independent check at any time, write into a separate output directory.

```sh
sudo -u fliplab python3 /usr/local/lib/flip-lab/coverage_48h.py /var/lib/flip-lab/live /var/lib/flip-lab/check --verify
```

Before using the archive for execution analysis, review missing minutes, stale time, missing files, gaps and product availability. Compare an in-game screenshot showing both instant prices with the same product and nearby source time. Record UTC time, quantity and side. No order is needed.
