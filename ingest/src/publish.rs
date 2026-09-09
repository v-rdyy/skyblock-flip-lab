//! Redis Streams publisher for Layer 1 ticks.
//!
//! Stream: `stream:bazaar` (single shared stream, SPEC §3 Layer 2).
//! Each XADD entry has two fields:
//!   product_id : the item id (enables O(1) consumer-side filtering)
//!   data       : full Tick as a JSON string
//!
//! One entry per product per poll. Consumers group on `stream:bazaar` and
//! filter by `product_id` downstream (SPEC §3 Layer 2 note).

use crate::tick::Tick;

pub const STREAM_KEY: &str = "stream:bazaar";

pub async fn publish_tick(
    conn: &mut redis::aio::MultiplexedConnection,
    tick: &Tick,
) -> Result<(), redis::RedisError> {
    let payload = match serde_json::to_string(tick) {
        Ok(s) => s,
        Err(e) => {
            tracing::warn!("Tick serialization failed for {}: {e}", tick.product_id);
            return Ok(());
        }
    };

    // XADD stream:bazaar MAXLEN ~ 5000000 * product_id <id> data <json>
    // ~ = approximate trim (cheaper than exact; Redis trims at macro-node
    // boundaries, so actual length stays within a few hundred of the cap).
    // 5M covers ~12h of overnight collection with headroom:
    //   ~1,540 items/poll × ~180 polls/h × 12h ≈ 3.3M entries.
    let _id: String = redis::cmd("XADD")
        .arg(STREAM_KEY)
        .arg("MAXLEN")
        .arg("~")
        .arg(5_000_000u64)
        .arg("*")
        .arg("product_id")
        .arg(&tick.product_id)
        .arg("data")
        .arg(&payload)
        .query_async(conn)
        .await?;

    Ok(())
}
