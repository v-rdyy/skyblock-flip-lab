ALTER TABLE bazaar_ticks
    ADD COLUMN IF NOT EXISTS data_source TEXT NOT NULL DEFAULT 'hypixel_live',
    ADD COLUMN IF NOT EXISTS source_interval_ms INTEGER,
    ADD COLUMN IF NOT EXISTS order_counts_observed BOOLEAN NOT NULL DEFAULT TRUE;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'bazaar_ticks_data_source_check'
    ) THEN
        ALTER TABLE bazaar_ticks
            ADD CONSTRAINT bazaar_ticks_data_source_check
            CHECK (data_source IN ('hypixel_live', 'coflnet'));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS bazaar_ticks_source_time_idx
    ON bazaar_ticks (data_source, timestamp DESC);
