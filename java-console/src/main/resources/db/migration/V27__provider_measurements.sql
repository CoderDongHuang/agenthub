ALTER TABLE execution_trace
    ADD COLUMN usage_source TEXT NOT NULL DEFAULT 'unknown',
    ADD COLUMN cost_source TEXT NOT NULL DEFAULT 'unknown',
    ADD COLUMN provider_error_type TEXT,
    ALTER COLUMN input_tokens DROP NOT NULL,
    ALTER COLUMN output_tokens DROP NOT NULL,
    ALTER COLUMN total_cost DROP NOT NULL;
