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
pub const STREAM_MAXLEN: u64 = 5_000_000;

fn publish_command(tick: &Tick) -> Result<redis::Cmd, serde_json::Error> {
    let payload = serde_json::to_string(tick)?;
    let mut command = redis::cmd("XADD");
    command
        .arg(STREAM_KEY)
        .arg("MAXLEN")
        .arg("~")
        .arg(STREAM_MAXLEN)
        .arg("*")
        .arg("product_id")
        .arg(&tick.product_id)
        .arg("data")
        .arg(payload);
    Ok(command)
}

fn publish_pipeline(ticks: &[Tick]) -> (redis::Pipeline, usize) {
    let mut pipeline = redis::pipe();
    let mut serialized = 0;
    for tick in ticks {
        match publish_command(tick) {
            Ok(command) => {
                pipeline.add_command(command).ignore();
                serialized += 1;
            }
            Err(error) => {
                tracing::warn!("Tick serialization failed for {}: {error}", tick.product_id);
            }
        }
    }
    (pipeline, serialized)
}

pub async fn publish_ticks(
    conn: &mut redis::aio::MultiplexedConnection,
    ticks: &[Tick],
) -> Result<usize, redis::RedisError> {
    let (pipeline, serialized) = publish_pipeline(ticks);
    if serialized == 0 {
        return Ok(0);
    }

    // Pipeline XADD stream:bazaar MAXLEN ~ 5000000 * product_id <id> data <json>
    // ~ = approximate trim (cheaper than exact; Redis trims at macro-node
    // boundaries, so actual length stays within a few hundred of the cap).
    // 5M covers ~12h of overnight collection with headroom:
    //   ~1,540 items/poll × ~180 polls/h × 12h ≈ 3.3M entries.
    pipeline.query_async::<()>(conn).await?;

    Ok(serialized)
}

#[cfg(test)]
mod tests {
    use super::{publish_command, publish_pipeline, STREAM_KEY, STREAM_MAXLEN};
    use crate::tick::Tick;

    #[test]
    fn builds_the_expected_bounded_redis_stream_publish() {
        let tick = Tick {
            product_id: "ENCHANTED_TEST".to_owned(),
            buy_price: 101.5,
            sell_price: 100.25,
            buy_volume: 123,
            sell_volume: 456,
            buy_orders: 7,
            sell_orders: 8,
            timestamp: 1_700_000_000_000,
        };

        let packed = publish_command(&tick).unwrap().get_packed_command();
        let wire = String::from_utf8(packed).unwrap();

        assert!(wire.starts_with("*10\r\n$4\r\nXADD\r\n"));
        assert!(wire.contains(&format!("\r\n{}\r\n", STREAM_KEY)));
        assert!(wire.contains("\r\nMAXLEN\r\n"));
        assert!(wire.contains("\r\n~\r\n"));
        assert!(wire.contains(&format!("\r\n{}\r\n", STREAM_MAXLEN)));
        assert!(wire.contains("\r\nproduct_id\r\n"));
        assert!(wire.contains("\r\nENCHANTED_TEST\r\n"));
        assert!(wire.contains("\r\ndata\r\n"));
        assert!(wire.contains("\"timestamp\":1700000000000"));
    }

    #[test]
    fn batches_multiple_ticks_into_one_redis_pipeline() {
        let ticks = [
            Tick {
                product_id: "FIRST".to_owned(),
                buy_price: 2.0,
                sell_price: 1.0,
                buy_volume: 3,
                sell_volume: 4,
                buy_orders: 5,
                sell_orders: 6,
                timestamp: 7,
            },
            Tick {
                product_id: "SECOND".to_owned(),
                buy_price: 20.0,
                sell_price: 10.0,
                buy_volume: 30,
                sell_volume: 40,
                buy_orders: 50,
                sell_orders: 60,
                timestamp: 70,
            },
        ];

        let (pipeline, count) = publish_pipeline(&ticks);
        let wire = String::from_utf8(pipeline.get_packed_pipeline()).unwrap();

        assert_eq!(count, 2);
        assert_eq!(wire.matches("$4\r\nXADD\r\n").count(), 2);
        assert!(wire.contains("\r\nFIRST\r\n"));
        assert!(wire.contains("\r\nSECOND\r\n"));
    }
}
