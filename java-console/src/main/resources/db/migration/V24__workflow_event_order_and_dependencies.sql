ALTER TABLE workspace_execution ADD COLUMN event_sequence BIGINT NOT NULL DEFAULT 0;
ALTER TABLE workflow_execution_event ADD COLUMN sequence BIGINT;
ALTER TABLE workflow_execution_event ADD COLUMN parent_event_id BIGINT;
ALTER TABLE workflow_execution_event ADD COLUMN causation_id BIGINT;

WITH ordered AS (
    SELECT id, ROW_NUMBER() OVER (PARTITION BY execution_id ORDER BY created_at,id) AS position
    FROM workflow_execution_event
)
UPDATE workflow_execution_event event SET sequence=ordered.position FROM ordered WHERE event.id=ordered.id;
UPDATE workspace_execution execution SET event_sequence=counts.maximum
FROM (SELECT execution_id,MAX(sequence) AS maximum FROM workflow_execution_event GROUP BY execution_id) counts
WHERE execution.id=counts.execution_id;

ALTER TABLE workflow_execution_event ALTER COLUMN sequence SET NOT NULL;
ALTER TABLE workflow_execution_event ADD CONSTRAINT uq_workflow_event_sequence UNIQUE (execution_id,sequence);
ALTER TABLE workflow_execution_event ADD CONSTRAINT uq_workflow_event_identity UNIQUE (execution_id,id);
ALTER TABLE workflow_execution_event ADD CONSTRAINT fk_workflow_event_parent
    FOREIGN KEY (execution_id,parent_event_id) REFERENCES workflow_execution_event(execution_id,id);
ALTER TABLE workflow_execution_event ADD CONSTRAINT fk_workflow_event_cause
    FOREIGN KEY (execution_id,causation_id) REFERENCES workflow_execution_event(execution_id,id);

CREATE TABLE workflow_node_dependency (
    id BIGSERIAL PRIMARY KEY,
    execution_id BIGINT NOT NULL REFERENCES workspace_execution(id) ON DELETE CASCADE,
    from_node VARCHAR(100) NOT NULL,
    to_node VARCHAR(100) NOT NULL,
    dependency_type VARCHAR(10) NOT NULL CHECK (dependency_type IN ('control','input')),
    input_ref JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX idx_workflow_dependency_target ON workflow_node_dependency(execution_id,to_node);

CREATE FUNCTION assign_workflow_event_sequence() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    -- The execution row serializes event writers, including approval and retry writers.
    UPDATE workspace_execution SET event_sequence=event_sequence+1
        WHERE id=NEW.execution_id RETURNING event_sequence INTO NEW.sequence;
    IF NEW.node_id IS NOT NULL THEN
        SELECT id INTO NEW.parent_event_id FROM workflow_execution_event
            WHERE execution_id=NEW.execution_id AND event_type='node_started'
              AND node_id=CASE WHEN NEW.event_type='node_started' THEN NEW.payload->>'parentNodeId' ELSE NEW.node_id END
            ORDER BY sequence DESC LIMIT 1;
        IF NEW.event_type='node_started' THEN
            SELECT event.id INTO NEW.causation_id FROM workflow_execution_event event
                JOIN workflow_node_dependency dependency ON dependency.execution_id=event.execution_id AND dependency.from_node=event.node_id
                WHERE event.execution_id=NEW.execution_id AND dependency.to_node=NEW.node_id AND event.event_type='node_completed'
                ORDER BY event.sequence DESC LIMIT 1;
        ELSE
            NEW.causation_id := NEW.parent_event_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER workflow_event_sequence BEFORE INSERT ON workflow_execution_event
    FOR EACH ROW EXECUTE FUNCTION assign_workflow_event_sequence();
