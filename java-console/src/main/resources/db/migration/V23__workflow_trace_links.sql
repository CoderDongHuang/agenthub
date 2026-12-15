ALTER TABLE workflow_node_run ADD COLUMN trace_id UUID REFERENCES execution_trace(trace_id) ON DELETE SET NULL;
ALTER TABLE workflow_node_run ADD COLUMN agent_version_id BIGINT;
ALTER TABLE workflow_node_run ADD COLUMN agent_version INT;
ALTER TABLE workflow_node_run ADD COLUMN model VARCHAR(100);
CREATE INDEX idx_workflow_node_trace ON workflow_node_run(trace_id) WHERE trace_id IS NOT NULL;
