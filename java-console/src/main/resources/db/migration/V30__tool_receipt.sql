CREATE TABLE workflow_tool_receipt (
    tenant_id bigint NOT NULL,
    dispatch_id uuid NOT NULL,
    fingerprint text NOT NULL,
    result text,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dispatch_id)
);
