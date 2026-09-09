CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS bazaar_features (
    product_id TEXT NOT NULL,
    timestamp BIGINT NOT NULL,
    mid_price DOUBLE PRECISION NOT NULL,
    spread DOUBLE PRECISION NOT NULL,
    spread_pct DOUBLE PRECISION NOT NULL,
    momentum_5t DOUBLE PRECISION,
    momentum_20t DOUBLE PRECISION,
    volatility_20t DOUBLE PRECISION,
    volume_imbalance DOUBLE PRECISION,
    label_direction_5t TEXT NOT NULL
        CHECK (label_direction_5t IN ('up', 'down', 'flat')),
    PRIMARY KEY (product_id, timestamp)
);

SELECT create_hypertable(
    'bazaar_features',
    by_range('timestamp', 86400000),
    if_not_exists => TRUE
);

CREATE INDEX IF NOT EXISTS bazaar_features_product_time_desc_idx
    ON bazaar_features (product_id, timestamp DESC);
