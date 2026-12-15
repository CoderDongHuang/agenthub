package com.agenthub.workflow.service;

import com.agenthub.grpc.PythonAgentClient;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

@EnabledIfEnvironmentVariable(named = "WORKFLOW_TEST_JDBC_URL", matches = ".+")
class WorkflowPostgresTest {
    @Test void migratesAndPersistsSnapshotArtifactsAndAllFailures() throws Exception {
        String schema = "workflow_test_" + UUID.randomUUID().toString().replace("-", "");
        DriverManagerDataSource source = new DriverManagerDataSource(System.getenv("WORKFLOW_TEST_JDBC_URL"),
                System.getenv("WORKFLOW_TEST_DB_USER"), System.getenv("WORKFLOW_TEST_DB_PASSWORD"));
        Properties properties = new Properties();
        properties.setProperty("currentSchema", schema);
        source.setConnectionProperties(properties);
        JdbcTemplate jdbc = new JdbcTemplate(source);
        try {
            Flyway.configure().dataSource(source).schemas(schema).defaultSchema(schema).load().migrate();
            ObjectMapper mapper = new ObjectMapper();
            PythonAgentClient runtime = mock(PythonAgentClient.class);
            WorkflowAutomationService service = new WorkflowAutomationService(jdbc, mapper, runtime, "http://localhost:1", "test", mock(WorkflowFailureInjection.class),
                    new WorkflowDefinitionSnapshot(jdbc, mapper, new com.agenthub.release.service.AgentVersionService(jdbc, mapper)),
                    new com.agenthub.observability.service.TraceService(jdbc, mapper));
            Map<String, Object> definition = Map.of("nodes", List.of(Map.of("id", "entry", "type", "entry"),
                    Map.of("id", "out", "type", "output", "inputRefs", List.of(Map.of("fromNodeId", "entry", "outputKey", "message")))));
            Long workflow = jdbc.queryForObject("INSERT INTO workspace_resource(tenant_id,resource_type,resource_key,name,config) VALUES (7,'workflow','test','test',?::jsonb) RETURNING id", Long.class, mapper.writeValueAsString(definition));
            long execution = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of("message", "artifact"), "success").get("executionId")).longValue();
            jdbc.update("UPDATE workspace_resource SET config='{}'::jsonb WHERE id=?", workflow);
            service.processQueuedExecutions();
            assertEquals("completed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, execution));
            assertEquals("artifact", jdbc.queryForObject("SELECT result->'steps'->1->'output'->>'message' FROM workspace_execution WHERE id=?", String.class, execution));
            assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=?", Integer.class, execution));
            Map<String, Object> failing = Map.of("nodes", List.of(Map.of("id", "a", "type", "unsupported", "agentId", 1), Map.of("id", "b", "type", "unsupported", "agentId", 2), Map.of("id", "c", "type", "unsupported", "agentId", 3)), "edges", List.of());
            jdbc.update("UPDATE workspace_resource SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(failing), workflow);
            long failed = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "failure").get("executionId")).longValue();
            service.processQueuedExecutions();
            WorkflowDiagnosticsService diagnostics = new WorkflowDiagnosticsService(jdbc);
            Map<String, Object> report = diagnostics.get(7, failed);
            assertEquals("failed", report.get("status"));
            assertEquals(3, ((List<?>) report.get("failures")).size());
            assertEquals(3, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_execution_event WHERE execution_id=? AND event_type='execution_error' AND node_id IS NOT NULL AND payload->>'errorType'='VALIDATION_ERROR'", Integer.class, failed));
            assertThrows(NoSuchElementException.class, () -> diagnostics.get(8, failed));
            verifyNoInteractions(runtime);
            Long agent = jdbc.queryForObject("INSERT INTO agent_definition(tenant_id,name,system_prompt,model,status) VALUES (7,'Frozen','original prompt','original-model','published') RETURNING id", Long.class);
            Map<String, Object> childDefinition = Map.of("nodes", List.of(Map.of("id", "nested-agent", "type", "agent", "agentId", agent)));
            Long template = jdbc.queryForObject("INSERT INTO workflow_template(tenant_id,template_key,name,config) VALUES (7,'nested','nested',?::jsonb) RETURNING id", Long.class, mapper.writeValueAsString(childDefinition));
            Map<String, Object> nested = Map.of("nodes", List.of(Map.of("id", "sub", "type", "subflow", "templateId", template)));
            jdbc.update("UPDATE workspace_resource SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(nested), workflow);
            long frozen = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of("message", "test"), "frozen").get("executionId")).longValue();
            jdbc.update("UPDATE agent_definition SET model='changed-model',system_prompt='changed' WHERE id=?", agent);
            jdbc.update("UPDATE workflow_template SET config='{}'::jsonb WHERE id=?", template);
            var request = org.mockito.ArgumentCaptor.forClass(com.agenthub.grpc.stub.ExecutionRequest.class);
            service.processQueuedExecutions();
            verify(runtime).executeAgent(request.capture(), any(), any(), any());
            Map<?, ?> config = mapper.readValue(request.getValue().getVariablesOrThrow("agent_snapshot"), Map.class);
            assertEquals("original-model", config.get("model"));
            assertEquals("original prompt", config.get("systemPrompt"));
            assertEquals("completed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, frozen));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run n JOIN execution_trace t ON t.trace_id=n.trace_id WHERE n.execution_id=? AND n.node_id='sub/nested-agent' AND n.model='original-model' AND t.status='success'", Integer.class, frozen));
            assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM execution_span s JOIN execution_trace t ON s.trace_id=t.trace_id WHERE t.tenant_id=7 AND (s.input<>'{}'::jsonb OR s.output<>'{}'::jsonb)", Integer.class));
        } finally {
            jdbc.execute("DROP SCHEMA IF EXISTS " + schema + " CASCADE");
        }
    }
}
