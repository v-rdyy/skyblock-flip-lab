//! Layer 1 tick struct (SPEC §3).

use serde::{Deserialize, Serialize};

/// One raw tick per item per poll — the Layer 1 data contract from SPEC §3.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Tick {
    pub product_id: String,
    pub buy_price: f64,
    pub sell_price: f64,
    pub buy_volume: u64,
    pub sell_volume: u64,
    pub buy_orders: u32,
    pub sell_orders: u32,
    pub timestamp: i64, // unix ms (= API lastUpdated for this poll)
}

impl Tick {
    pub fn from_product(product: &crate::api::Product, timestamp: i64) -> Option<Self> {
        let qs = &product.quick_status;
        // Sanity-guard: skip items the API returned with zero or inverted prices.
        if qs.buy_price <= 0.0 || qs.sell_price <= 0.0 {
            return None;
        }
        Some(Tick {
            product_id: product.product_id.clone(),
            buy_price: qs.buy_price,
            sell_price: qs.sell_price,
            buy_volume: qs.buy_volume,
            sell_volume: qs.sell_volume,
            buy_orders: qs.buy_orders,
            sell_orders: qs.sell_orders,
            timestamp,
        })
    }
}
