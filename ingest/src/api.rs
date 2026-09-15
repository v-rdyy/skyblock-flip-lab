//! Hypixel Bazaar API types and fetch logic.
//!
//! Field-name mapping (API camelCase → SPEC snake_case):
//!   buyPrice        → buy_price   (insta-buy cost, top sell-offer book)
//!   sellPrice       → sell_price  (insta-sell proceeds, top buy-order book)
//!   buyVolume       → buy_volume  (outstanding buy-order quantity, instantaneous)
//!   sellVolume      → sell_volume (outstanding sell-offer quantity, instantaneous)
//!   buyOrders       → buy_orders
//!   sellOrders      → sell_orders
//!   lastUpdated     → timestamp   (unix ms, one value per full snapshot)
//!
//! buyMovingWeek / sellMovingWeek are NOT captured in Layer 1 — they belong to
//! the screener (Stage 1) and are not needed for tick-level feature engineering.

use serde::Deserialize;
use std::collections::HashMap;

pub const BAZAAR_API: &str = "https://api.hypixel.net/skyblock/bazaar";

#[derive(Debug, Default)]
pub struct SnapshotCursor {
    last_updated: Option<i64>,
}

impl SnapshotCursor {
    pub fn should_publish(&mut self, timestamp: i64) -> bool {
        if timestamp <= 0 || self.last_updated.is_some_and(|last| timestamp <= last) {
            return false;
        }
        self.last_updated = Some(timestamp);
        true
    }
}

#[derive(Debug, Deserialize)]
pub struct BazaarResponse {
    pub success: bool,
    #[serde(rename = "lastUpdated")]
    pub last_updated: i64,
    pub products: HashMap<String, Product>,
}

#[derive(Debug, Deserialize)]
pub struct Product {
    pub product_id: String,
    pub quick_status: QuickStatus,
}

#[derive(Debug, Deserialize)]
pub struct QuickStatus {
    #[serde(rename = "buyPrice")]
    pub buy_price: f64,
    #[serde(rename = "sellPrice")]
    pub sell_price: f64,
    /// Outstanding buy-order quantity (book depth, instantaneous snapshot).
    #[serde(rename = "buyVolume")]
    pub buy_volume: u64,
    /// Outstanding sell-offer quantity (book depth, instantaneous snapshot).
    #[serde(rename = "sellVolume")]
    pub sell_volume: u64,
    #[serde(rename = "buyOrders")]
    pub buy_orders: u32,
    #[serde(rename = "sellOrders")]
    pub sell_orders: u32,
}

pub async fn fetch_bazaar(client: &reqwest::Client) -> anyhow::Result<BazaarResponse> {
    let resp = client
        .get(BAZAAR_API)
        .send()
        .await?
        .error_for_status()?
        .json::<BazaarResponse>()
        .await?;
    if !resp.success {
        anyhow::bail!("API returned success=false");
    }
    Ok(resp)
}

#[cfg(test)]
mod tests {
    use super::SnapshotCursor;

    #[test]
    fn snapshot_cursor_accepts_newer_and_skips_unchanged_or_older_snapshots() {
        let mut cursor = SnapshotCursor::default();

        assert!(cursor.should_publish(1_000));
        assert!(!cursor.should_publish(1_000));
        assert!(!cursor.should_publish(999));
        assert!(cursor.should_publish(1_001));
    }

    #[test]
    fn snapshot_cursor_rejects_non_positive_timestamps() {
        let mut cursor = SnapshotCursor::default();

        assert!(!cursor.should_publish(0));
        assert!(!cursor.should_publish(-1));
    }
}
