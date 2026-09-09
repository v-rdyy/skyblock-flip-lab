mod api;
mod publish;
mod tick;

use std::time::Duration;
use tracing::{error, info, warn};

const POLL_INTERVAL: Duration = Duration::from_secs(20);
const REDIS_URL: &str = "redis://127.0.0.1:6379";

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::from_default_env()
                .add_directive("ingest=info".parse().unwrap()),
        )
        .init();

    let http = reqwest::Client::builder()
        .timeout(Duration::from_secs(15))
        .build()?;

    let redis_client = redis::Client::open(REDIS_URL)?;
    let mut redis_conn = redis_client.get_multiplexed_async_connection().await?;

    info!(
        "Ingestor started — polling every {}s",
        POLL_INTERVAL.as_secs()
    );

    let mut last_updated: i64 = 0;

    loop {
        match api::fetch_bazaar(&http).await {
            Err(e) => {
                error!("API fetch failed: {e}");
            }
            Ok(resp) => {
                if resp.last_updated == last_updated {
                    info!(
                        "Snapshot unchanged (lastUpdated={}), skipping",
                        resp.last_updated
                    );
                } else {
                    last_updated = resp.last_updated;
                    let ts = resp.last_updated;
                    let mut published: u32 = 0;
                    let mut skipped: u32 = 0;

                    for product in resp.products.values() {
                        match tick::Tick::from_product(product, ts) {
                            None => skipped += 1,
                            Some(t) => {
                                if let Err(e) = publish::publish_tick(&mut redis_conn, &t).await {
                                    warn!("Redis publish failed for {}: {e}", t.product_id);
                                } else {
                                    published += 1;
                                }
                            }
                        }
                    }

                    info!(
                        "Poll ts={ts}: published={published} skipped={skipped} \
                         stream={}",
                        publish::STREAM_KEY
                    );
                }
            }
        }

        tokio::time::sleep(POLL_INTERVAL).await;
    }
}
