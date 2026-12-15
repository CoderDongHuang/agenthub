ALTER TABLE workspace_execution ADD COLUMN definition_snapshot JSONB;

CREATE TABLE workflow_node_run (
    execution_id BIGINT NOT NULL REFERENCES workspace_execution(id) ON DELETE CASCADE,
    node_id VARCHAR(100) NOT NULL,
    agent_id BIGINT,
    status VARCHAR(40) NOT NULL,
    error_type VARCHAR(40),
    attempt INT NOT NULL DEFAULT 1,
    upstream_input_source JSONB NOT NULL DEFAULT '[]'::jsonb,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (execution_id, node_id, attempt)
);
CREATE INDEX idx_workflow_node_failure ON workflow_node_run(execution_id, status);
