ALTER TABLE execution_trace ADD COLUMN owner_id bigint;
CREATE INDEX execution_trace_owner ON execution_trace(tenant_id, owner_id, started_at DESC);
