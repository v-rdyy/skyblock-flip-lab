CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS bazaar_ticks (
    product_id TEXT NOT NULL,
    timestamp BIGINT NOT NULL,
    buy_price DOUBLE PRECISION NOT NULL,
    sell_price DOUBLE PRECISION NOT NULL,
    buy_volume BIGINT NOT NULL,
    sell_volume BIGINT NOT NULL,
    buy_orders INTEGER NOT NULL,
    sell_orders INTEGER NOT NULL,
    PRIMARY KEY (product_id, timestamp)
);

SELECT create_hypertable(
    'bazaar_ticks',
    by_range('timestamp', 86400000),
    if_not_exists => TRUE
);

CREATE INDEX IF NOT EXISTS bazaar_ticks_time_desc_idx
    ON bazaar_ticks (timestamp DESC);
