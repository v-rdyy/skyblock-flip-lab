use anyhow::{ensure, Context, Result};
use flate2::{write::GzEncoder, Compression};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs::{self, OpenOptions};
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const BAZAAR_URL: &str = "https://api.hypixel.net/v2/skyblock/bazaar";
const MIN_INTERVAL_SECONDS: u64 = 60;

#[derive(Deserialize)]
struct Header {
    success: bool,
    #[serde(rename = "lastUpdated")]
    source_at_ms: u64,
    products: serde_json::Map<String, Value>,
}

fn clock_ms() -> Result<u64> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_millis()
        .try_into()?)
}

fn archive(dir: &Path, original: &[u8], received_at_ms: u64) -> Result<(bool, u64, usize)> {
    let header: Header = serde_json::from_slice(original).context("parsing Bazaar response")?;
    ensure!(
        header.success && header.source_at_ms > 0 && !header.products.is_empty(),
        "Bazaar response did not contain a successful snapshot"
    );
    ensure!(
        header.source_at_ms <= received_at_ms,
        "source timestamp ahead of receipt clock"
    );

    let target = dir.join(format!("{}.json.gz", header.source_at_ms));
    let temp = dir.join(format!(
        ".{}-{}-{}.part",
        header.source_at_ms,
        received_at_ms,
        std::process::id()
    ));
    if target.exists() || target.with_extension("").exists() {
        return Ok((false, header.source_at_ms, header.products.len()));
    }
    let output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temp)?;
    let mut file = GzEncoder::new(output, Compression::fast());
    let result = (|| -> Result<bool> {
        write!(
            file,
            "{{\"source\":\"hypixel_bazaar_v2\",\"received_at_ms\":{received_at_ms},\"payload\":"
        )?;
        file.write_all(original)?;
        file.write_all(b"}\n")?;
        file.finish()?.sync_all()?;
        match fs::hard_link(&temp, &target) {
            Ok(()) => Ok(true),
            Err(error) if error.kind() == ErrorKind::AlreadyExists => Ok(false),
            Err(error) => Err(error.into()),
        }
    })();
    let cleanup = fs::remove_file(&temp);
    let created = result?;
    cleanup?;
    Ok((created, header.source_at_ms, header.products.len()))
}

const STALE_MS: u64 = 120_000;
const GAP_MS: u64 = 90_000;
const RESERVE_BYTES: u64 = 8 * 1024 * 1024 * 1024;

#[derive(Serialize, Deserialize, Default, Debug)]
struct Poll {
    started_ms: u64,
    completed_ms: Option<u64>,
    interval_ms: u64,
    status: String,
    http: Option<u16>,
    error: Option<String>,
    products: Option<usize>,
    source_ms: Option<u64>,
    receipt_ms: Option<u64>,
    latest_source_ms: Option<u64>,
    latest_receipt_ms: Option<u64>,
    source_step_ms: Option<u64>,
    receipt_step_ms: Option<u64>,
    gap: bool,
    stale_by_ms: Option<u64>,
    failures: u32,
    retry_after_ms: u64,
    next_ms: u64,
}

impl Poll {
    fn begin(last: &Poll, now: u64, interval_ms: u64) -> Self {
        Self {
            started_ms: now,
            interval_ms,
            status: "started".into(),
            latest_source_ms: last.latest_source_ms,
            latest_receipt_ms: last.latest_receipt_ms,
            failures: last.failures,
            next_ms: now + interval_ms,
            ..Self::default()
        }
    }
    fn record(&mut self, created: bool, source: u64, receipt: u64, products: usize) {
        self.source_ms = Some(source);
        self.receipt_ms = Some(receipt);
        self.products = Some(products);
        self.status = if !created {
            "duplicate"
        } else if self.latest_source_ms.is_some_and(|s| s >= source) {
            "late"
        } else {
            self.source_step_ms = self.latest_source_ms.map(|s| source - s);
            self.receipt_step_ms = self.latest_receipt_ms.map(|r| receipt.saturating_sub(r));
            self.gap = self
                .source_step_ms
                .into_iter()
                .chain(self.receipt_step_ms)
                .any(|d| d > GAP_MS);
            self.latest_source_ms = Some(source);
            self.latest_receipt_ms = Some(receipt);
            if receipt - source > STALE_MS {
                "stale"
            } else {
                "saved"
            }
        }
        .into();
    }
    fn finish(&mut self, now: u64) {
        self.completed_ms = Some(now);
        self.stale_by_ms = self
            .latest_source_ms
            .map(|s| now.saturating_sub(s).saturating_sub(STALE_MS));
        if self.error.is_some() {
            self.failures = self.failures.saturating_add(1);
            let wait = (self.interval_ms * (1 << self.failures.min(5))).min(1_800_000);
            self.next_ms = self
                .next_ms
                .max(now.saturating_add(wait.max(self.retry_after_ms)));
        } else {
            self.failures = 0;
        }
    }
    // Each poll is its own atomic checkpoint. A crash leaves a visible "started" record.
    fn persist(&self, log: &Path) -> Result<()> {
        let tmp = log.join(".checkpoint");
        let mut file = fs::File::create(&tmp)?;
        serde_json::to_writer(&mut file, self)?;
        file.sync_all()?;
        fs::rename(tmp, log.join(format!("{}.json", self.started_ms)))?;
        fs::File::open(log)?.sync_all()?;
        Ok(())
    }
}

fn resume(log: &Path) -> Result<Poll> {
    let mut latest = None;
    for entry in fs::read_dir(log)? {
        let path = entry?.path();
        if path.extension().is_some_and(|s| s == "json") {
            let ms = path.file_stem().unwrap().to_string_lossy().parse::<u64>()?;
            latest = Some(latest.map_or(ms, |t: u64| t.max(ms)));
        }
    }
    match latest {
        None => Ok(Poll::default()),
        Some(t) => Ok(serde_json::from_slice(&fs::read(
            log.join(format!("{t}.json")),
        )?)?),
    }
}

fn retry_after(value: &str, now: u64) -> Option<u64> {
    if let Ok(s) = value.parse::<u64>() {
        return s.checked_mul(1000);
    }
    let date = httpdate::parse_http_date(value)
        .ok()?
        .duration_since(UNIX_EPOCH)
        .ok()?;
    Some((date.as_millis() as u64).saturating_sub(now))
}

async fn fetch(client: &reqwest::Client, dir: &Path, poll: &mut Poll) -> Result<()> {
    ensure!(
        fs2::available_space(dir)? >= RESERVE_BYTES,
        "less than 8 GiB free, collection paused"
    );
    let response = client.get(BAZAAR_URL).send().await?;
    poll.http = Some(response.status().as_u16());
    if let Some(header) = response.headers().get(reqwest::header::RETRY_AFTER) {
        poll.retry_after_ms = retry_after(header.to_str()?, clock_ms()?).unwrap_or_default();
    }
    let body = response.error_for_status()?.bytes().await?;
    let receipt = clock_ms()?;
    let (created, source, products) = archive(dir, &body, receipt)?;
    if created {
        fs::File::open(dir)?.sync_all()?;
    }
    poll.record(created, source, receipt, products);
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|arg| arg == "--help") {
        println!("Usage: flip-capture [DIRECTORY [--continuous|COUNT [POLL_SECONDS]]]");
        println!(
            "Defaults: artifacts/flip-lab/live, 1 poll, 60 seconds. Phase 0 uses --continuous 60."
        );
        return Ok(());
    }
    ensure!(args.len() <= 3, "see flip-capture --help");
    let dir = PathBuf::from(
        args.first()
            .map_or("artifacts/flip-lab/live", String::as_str),
    );
    let count = match args.get(1).map(String::as_str) {
        Some("--continuous") => None,
        other => Some(other.unwrap_or("1").parse::<u64>()?),
    };
    let interval: u64 = args
        .get(2)
        .map(|s| s.parse())
        .transpose()?
        .unwrap_or(MIN_INTERVAL_SECONDS);
    ensure!(
        count != Some(0) && (MIN_INTERVAL_SECONDS..=86_400).contains(&interval),
        "positive count and 60 to 86400 seconds required"
    );
    ensure!(
        count.is_some() || interval == 60,
        "continuous Phase 0 cadence is fixed at 60 seconds"
    );
    let log = dir.join("polls");
    fs::create_dir_all(&log)?;
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(dir.join(".collector.lock"))?;
    fs2::FileExt::try_lock_exclusive(&lock).context("another collector owns this archive")?;
    let mut last = resume(&log)?;
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(20))
        .user_agent("SkyBlock-Bazaar-Flip-Lab/0.2")
        .build()?;
    let mut attempts = 0;
    let mut successes = 0;
    loop {
        while clock_ms()? < last.next_ms {
            tokio::time::sleep(Duration::from_millis(
                last.next_ms.saturating_sub(clock_ms()?).min(60_000),
            ))
            .await;
        }
        let mut poll = Poll::begin(&last, clock_ms()?, interval * 1000);
        poll.persist(&log)?;
        match fetch(&client, &dir, &mut poll).await {
            Ok(()) => successes += 1,
            Err(e) => {
                poll.status = if poll.http == Some(429) {
                    "throttled"
                } else {
                    "error"
                }
                .into();
                poll.error = Some(format!("{e:#}"));
            }
        }
        poll.finish(clock_ms()?);
        poll.persist(&log)?;
        println!("{}", serde_json::to_string(&poll)?);
        attempts += 1;
        if count == Some(attempts) {
            break;
        }
        last = poll;
    }
    ensure!(successes > 0, "no successful Bazaar responses");
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_archive_preserves_payload_and_deduplicates() -> Result<()> {
        let dir = std::env::temp_dir().join(format!(
            "flip-capture-{}-{}",
            std::process::id(),
            clock_ms()?
        ));
        fs::create_dir(&dir)?;
        let body =
            br#"{"success":true,"lastUpdated":123,"products":{"ITEM":{"buy_summary":[{}]}}}"#;
        let checked = (|| {
            assert_eq!(archive(&dir, body, 124)?, (true, 123, 1));
            assert_eq!(archive(&dir, body, 125)?, (false, 123, 1));
            let mut captured = Vec::new();
            std::io::Read::read_to_end(
                &mut flate2::read::GzDecoder::new(fs::File::open(dir.join("123.json.gz"))?),
                &mut captured,
            )?;
            assert!(captured.windows(body.len()).any(|window| window == body));
            let envelope: Value = serde_json::from_slice(&captured)?;
            assert_eq!(envelope["received_at_ms"], 124);
            assert_eq!(fs::read_dir(&dir)?.count(), 1);
            Ok(())
        })();
        fs::remove_dir_all(&dir)?;
        checked
    }

    #[test]
    fn throttle_backoff_persists_across_restart_and_resets() -> Result<()> {
        let log =
            std::env::temp_dir().join(format!("poll-test-{}-{}", std::process::id(), clock_ms()?));
        fs::create_dir(&log)?;
        let mut first = Poll::begin(&Poll::default(), 1000, 60000);
        first.persist(&log)?;
        assert_eq!(resume(&log)?.next_ms, 61000);
        first.http = Some(429);
        first.error = Some("throttled".into());
        first.retry_after_ms = retry_after("300", 1000).unwrap();
        first.finish(2000);
        first.persist(&log)?;
        let previous = resume(&log)?;
        assert_eq!(previous.next_ms, 302000);
        let mut second = Poll::begin(&previous, 302000, 60000);
        second.error = Some("timeout".into());
        second.finish(303000);
        assert_eq!(second.next_ms, 543000);
        let mut ok = Poll::begin(&second, 543000, 60000);
        ok.record(true, 540000, 544000, 100);
        ok.finish(545000);
        assert_eq!((ok.failures, ok.next_ms), (0, 603000));
        assert_eq!(
            retry_after("Thu, 01 Jan 1970 00:05:00 GMT", 1000),
            Some(299000)
        );
        fs::remove_dir_all(log)?;
        Ok(())
    }

    #[test]
    fn duplicate_or_old_books_cannot_refresh_a_stale_feed() {
        let mut a = Poll::begin(&Poll::default(), 100000, 60000);
        a.record(true, 99000, 102000, 20);
        let mut dup = Poll::begin(&a, 220000, 60000);
        dup.record(false, 99000, 221000, 20);
        dup.finish(222000);
        assert_eq!(dup.status, "duplicate");
        assert_eq!(dup.latest_receipt_ms, Some(102000));
        assert_eq!(dup.stale_by_ms, Some(3000));
        let mut late = Poll::begin(&dup, 280000, 60000);
        late.record(true, 98000, 281000, 20);
        assert_eq!(late.status, "late");
        assert_eq!(late.latest_source_ms, Some(99000));
    }

    #[test]
    fn cadence_allows_jitter_but_flags_a_missed_poll_on_either_clock() {
        let mut a = Poll::begin(&Poll::default(), 100000, 60000);
        a.record(true, 90000, 105000, 20);
        for (ds, dr, expected) in [
            (60020, 60070, false),
            (90000, 90000, false),
            (90001, 80000, true),
            (80000, 90001, true),
            (120000, 120000, true),
        ] {
            let mut b = Poll::begin(&a, 160000, 60000);
            b.record(true, 90000 + ds, 105000 + dr, 20);
            assert_eq!(b.gap, expected);
        }
    }
}
