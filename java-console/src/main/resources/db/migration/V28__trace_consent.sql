CREATE TABLE trace_consent (
    tenant_id bigint NOT NULL, owner_id bigint NOT NULL, agent_id bigint NOT NULL,
    expires_at timestamptz NOT NULL, PRIMARY KEY(tenant_id,owner_id,agent_id)
);
CREATE TABLE trace_excerpt (
    trace_id uuid PRIMARY KEY REFERENCES execution_trace(trace_id) ON DELETE CASCADE,
    tenant_id bigint NOT NULL, owner_id bigint NOT NULL, agent_id bigint NOT NULL,
    expires_at timestamptz NOT NULL, request_summary text NOT NULL, response_summary text,
    FOREIGN KEY(tenant_id,owner_id,agent_id) REFERENCES trace_consent ON DELETE CASCADE
);
CREATE INDEX trace_excerpt_expiry ON trace_excerpt(expires_at);
CREATE TABLE trace_consent_audit (
    tenant_id bigint NOT NULL, actor_id bigint NOT NULL, agent_id bigint NOT NULL,
    action text NOT NULL, trace_id uuid, recorded_at timestamptz NOT NULL DEFAULT now()
);
