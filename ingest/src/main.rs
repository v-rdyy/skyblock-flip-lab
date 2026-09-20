mod api;
mod publish;
mod tick;

use std::env;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tracing::{error, info, warn};

const DEFAULT_REDIS_URL: &str = "redis://127.0.0.1:6379";
const DEFAULT_HEARTBEAT_KEY: &str = "health:ingestor";
const DEFAULT_POLL_INTERVAL_SECONDS: u64 = 20;
const DEFAULT_HEARTBEAT_TTL_SECONDS: u64 = 90;
const DEFAULT_API_FAILURE_LIMIT: u32 = 3;

fn env_u64(name: &str, default: u64) -> anyhow::Result<u64> {
    match env::var(name) {
        Ok(value) => Ok(value.parse()?),
        Err(env::VarError::NotPresent) => Ok(default),
        Err(error) => Err(error.into()),
    }
}

async fn mark_heartbeat(
    connection: &mut redis::aio::MultiplexedConnection,
    key: &str,
    ttl_seconds: u64,
) -> anyhow::Result<()> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    let _: () = redis::cmd("SET")
        .arg(key)
        .arg(now)
        .arg("EX")
        .arg(ttl_seconds)
        .query_async(connection)
        .await?;
    Ok(())
}

async fn check_health(redis_url: &str, heartbeat_key: &str) -> anyhow::Result<()> {
    let client = redis::Client::open(redis_url)?;
    let mut connection = client.get_multiplexed_async_connection().await?;
    let exists: bool = redis::cmd("EXISTS")
        .arg(heartbeat_key)
        .query_async(&mut connection)
        .await?;
    if !exists {
        anyhow::bail!("missing or stale ingestor heartbeat: {heartbeat_key}");
    }
    Ok(())
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_ansi(false)
        .with_env_filter(
            tracing_subscriber::EnvFilter::from_default_env()
                .add_directive("ingest=info".parse().unwrap()),
        )
        .init();

    let redis_url = env::var("REDIS_URL").unwrap_or_else(|_| DEFAULT_REDIS_URL.to_owned());
    let heartbeat_key =
        env::var("INGEST_HEARTBEAT_KEY").unwrap_or_else(|_| DEFAULT_HEARTBEAT_KEY.to_owned());
    if env::args().any(|argument| argument == "--healthcheck") {
        return check_health(&redis_url, &heartbeat_key).await;
    }

    let poll_interval_seconds = env_u64("POLL_INTERVAL_SECONDS", DEFAULT_POLL_INTERVAL_SECONDS)?;
    let heartbeat_ttl_seconds = env_u64(
        "INGEST_HEARTBEAT_TTL_SECONDS",
        DEFAULT_HEARTBEAT_TTL_SECONDS,
    )?;
    let api_failure_limit = u32::try_from(env_u64(
        "API_FAILURE_LIMIT",
        u64::from(DEFAULT_API_FAILURE_LIMIT),
    )?)?;
    if poll_interval_seconds < DEFAULT_POLL_INTERVAL_SECONDS {
        anyhow::bail!("poll interval must be at least 20 seconds");
    }
    if heartbeat_ttl_seconds == 0 || api_failure_limit == 0 {
        anyhow::bail!("heartbeat TTL and API failure limit must be positive");
    }
    let poll_interval = Duration::from_secs(poll_interval_seconds);
    let mut poll_timer = tokio::time::interval(poll_interval);
    poll_timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);

    let http = reqwest::Client::builder()
        .timeout(Duration::from_secs(15))
        .build()?;

    let redis_client = redis::Client::open(redis_url)?;
    let mut redis_conn = redis_client.get_multiplexed_async_connection().await?;

    info!(
        "Ingestor started — polling every {}s",
        poll_interval.as_secs()
    );

    let mut snapshot_cursor = api::SnapshotCursor::default();
    let mut consecutive_api_failures: u32 = 0;

    loop {
        poll_timer.tick().await;
        let poll_started = Instant::now();
        match api::fetch_bazaar(&http).await {
            Err(e) => {
                consecutive_api_failures += 1;
                error!("API fetch failed: {e}");
                if consecutive_api_failures >= api_failure_limit {
                    anyhow::bail!("Bazaar API failed {consecutive_api_failures} consecutive times");
                }
            }
            Ok(resp) => {
                consecutive_api_failures = 0;
                if !snapshot_cursor.should_publish(resp.last_updated) {
                    info!(
                        "Snapshot unchanged, stale, or invalid (lastUpdated={}), skipping",
                        resp.last_updated
                    );
                } else {
                    let ts = resp.last_updated;
                    let mut skipped: u32 = 0;
                    let ticks: Vec<_> = resp
                        .products
                        .values()
                        .filter_map(|product| match tick::Tick::from_product(product, ts) {
                            Some(tick) => Some(tick),
                            None => {
                                skipped += 1;
                                None
                            }
                        })
                        .collect();
                    let published = match publish::publish_ticks(&mut redis_conn, &ticks).await {
                        Ok(count) => count,
                        Err(error) => {
                            warn!("Redis batch publish failed: {error}");
                            return Err(error.into());
                        }
                    };

                    info!(
                        "Poll ts={ts}: published={published} skipped={skipped} poll_ms={} \
                         stream={}",
                        poll_started.elapsed().as_millis(),
                        publish::STREAM_KEY
                    );
                }
                mark_heartbeat(&mut redis_conn, &heartbeat_key, heartbeat_ttl_seconds).await?;
            }
        }
    }
}
