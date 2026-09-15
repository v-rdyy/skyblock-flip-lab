//! Layer 1 tick struct (SPEC §3).

use serde::{Deserialize, Serialize};

/// One raw tick per item per poll — the Layer 1 data contract from SPEC §3.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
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
        // The Bazaar contract requires a finite, positive spread.
        if !qs.buy_price.is_finite()
            || !qs.sell_price.is_finite()
            || qs.buy_price <= 0.0
            || qs.sell_price <= 0.0
            || qs.sell_price >= qs.buy_price
        {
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

#[cfg(test)]
mod tests {
    use super::Tick;
    use crate::api::{Product, QuickStatus};

    fn product(buy_price: f64, sell_price: f64) -> Product {
        Product {
            product_id: "ENCHANTED_TEST".to_owned(),
            quick_status: QuickStatus {
                buy_price,
                sell_price,
                buy_volume: 123,
                sell_volume: 456,
                buy_orders: 7,
                sell_orders: 8,
            },
        }
    }

    #[test]
    fn converts_product_to_layer_one_tick() {
        let tick = Tick::from_product(&product(101.5, 100.25), 1_700_000_000_000).unwrap();

        assert_eq!(tick.product_id, "ENCHANTED_TEST");
        assert_eq!(tick.buy_price, 101.5);
        assert_eq!(tick.sell_price, 100.25);
        assert_eq!(tick.buy_volume, 123);
        assert_eq!(tick.sell_volume, 456);
        assert_eq!(tick.buy_orders, 7);
        assert_eq!(tick.sell_orders, 8);
        assert_eq!(tick.timestamp, 1_700_000_000_000);
    }

    #[test]
    fn rejects_non_positive_non_finite_equal_and_inverted_prices() {
        for (buy_price, sell_price) in [
            (0.0, 1.0),
            (1.0, 0.0),
            (-1.0, -2.0),
            (100.0, 100.0),
            (99.0, 100.0),
            (f64::NAN, 1.0),
            (2.0, f64::NAN),
            (f64::INFINITY, 1.0),
            (2.0, f64::NEG_INFINITY),
        ] {
            assert!(
                Tick::from_product(&product(buy_price, sell_price), 1).is_none(),
                "accepted invalid prices buy={buy_price:?} sell={sell_price:?}"
            );
        }
    }

    #[test]
    fn serializes_the_layer_one_contract_and_round_trips() {
        let tick = Tick::from_product(&product(101.5, 100.25), 1_700_000_000_000).unwrap();

        let payload = serde_json::to_value(&tick).unwrap();
        assert_eq!(payload["product_id"], "ENCHANTED_TEST");
        assert_eq!(payload["buy_price"], 101.5);
        assert_eq!(payload["sell_price"], 100.25);
        assert_eq!(payload["buy_volume"], 123);
        assert_eq!(payload["sell_volume"], 456);
        assert_eq!(payload["buy_orders"], 7);
        assert_eq!(payload["sell_orders"], 8);
        assert_eq!(payload["timestamp"], 1_700_000_000_000i64);
        assert_eq!(serde_json::from_value::<Tick>(payload).unwrap(), tick);
    }
}
