ALTER TABLE workflow_node_run ADD COLUMN dispatch_id uuid,
    ADD COLUMN reconciled_by bigint, ADD COLUMN reconciliation text,
    ADD COLUMN reconciled_at timestamptz;
CREATE UNIQUE INDEX workflow_dispatch_once ON workflow_node_run(execution_id,node_id)
    WHERE dispatch_id IS NOT NULL AND reconciliation IS DISTINCT FROM 'not_applied';
