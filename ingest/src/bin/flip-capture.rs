use anyhow::{bail, ensure, Context, Result};
use serde::Deserialize;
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

    let target = dir.join(format!("{}.json", header.source_at_ms));
    let temp = dir.join(format!(
        ".{}-{}-{}.part",
        header.source_at_ms,
        received_at_ms,
        std::process::id()
    ));
    if target.exists() {
        return Ok((false, header.source_at_ms, header.products.len()));
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temp)?;
    let result = (|| -> Result<bool> {
        write!(
            file,
            "{{\"source\":\"hypixel_bazaar_v2\",\"received_at_ms\":{received_at_ms},\"payload\":"
        )?;
        file.write_all(original)?;
        file.write_all(b"}\n")?;
        file.sync_all()?;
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

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|arg| arg == "--help") {
        println!("Usage: flip-capture [DIRECTORY [COUNT [POLL_SECONDS]]]");
        println!(
            "Defaults: artifacts/flip-lab/live, 1 poll, 60 seconds. Use a positive finite count."
        );
        return Ok(());
    }
    ensure!(args.len() <= 3, "see flip-capture --help");
    let dir = args
        .first()
        .map(PathBuf::from)
        .unwrap_or_else(|| "artifacts/flip-lab/live".into());
    let count: u32 = args.get(1).map(|v| v.parse()).transpose()?.unwrap_or(1);
    let interval: u64 = args
        .get(2)
        .map(|v| v.parse())
        .transpose()?
        .unwrap_or(MIN_INTERVAL_SECONDS);
    ensure!(count > 0, "capture count must be positive");
    ensure!(
        (MIN_INTERVAL_SECONDS..=86_400).contains(&interval),
        "poll interval must be 60 to 86400 seconds"
    );
    fs::create_dir_all(&dir)?;
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(20))
        .user_agent("SkyBlock-Bazaar-Flip-Lab/0.1")
        .build()?;
    let mut saved = 0;
    let mut duplicate = 0;
    let mut failed = 0;
    for attempt in 1..=count {
        let outcome = async {
            let response = client.get(BAZAAR_URL).send().await?.error_for_status()?;
            let body = response.bytes().await?;
            archive(&dir, &body, clock_ms()?)
        }
        .await;
        match outcome {
            Ok((true, timestamp, items)) => {
                saved += 1;
                println!("saved source_ms={timestamp} products={items}");
            }
            Ok((false, timestamp, _)) => {
                duplicate += 1;
                println!("duplicate source_ms={timestamp}");
            }
            Err(error) => {
                failed += 1;
                eprintln!("poll {attempt} failed: {error:#}");
                if error
                    .downcast_ref::<reqwest::Error>()
                    .and_then(reqwest::Error::status)
                    .is_some_and(|status| status.as_u16() == 429)
                {
                    bail!("upstream throttled the collector; end this capture and retry later");
                }
            }
        }
        if attempt < count {
            tokio::time::sleep(Duration::from_secs(interval)).await;
        }
    }
    println!("attempts={count} saved={saved} duplicate={duplicate} failed={failed}");
    ensure!(saved + duplicate > 0, "no successful Bazaar responses");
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
            let captured = fs::read(dir.join("123.json"))?;
            assert!(captured.windows(body.len()).any(|window| window == body));
            let envelope: Value = serde_json::from_slice(&captured)?;
            assert_eq!(envelope["received_at_ms"], 124);
            assert_eq!(fs::read_dir(&dir)?.count(), 1);
            Ok(())
        })();
        fs::remove_dir_all(&dir)?;
        checked
    }
}
