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
            var traces = new com.agenthub.observability.service.TraceService(jdbc, mapper);
            UUID measured = traces.start(7L, "measured", 1L, null, "demo", "test", "private");
            traces.finish(measured, "success", Map.of("input_tokens", "8", "output_tokens", "5", "usage_source", "provider",
                    "cost_usd", "0.00001300", "cost_source", "estimated_usd", "retry_count", "1", "provider_error", "RATE_LIMIT"), 15, null);
            var measurement = traces.get(7L, measured);
            assertEquals(8, measurement.get("input_tokens"));
            assertEquals("0.00001300", measurement.get("total_cost").toString());
            assertEquals("RATE_LIMIT", measurement.get("provider_error_type"));
            assertEquals(1, measurement.get("retry_count"));
            UUID unknown = traces.start(7L, "unknown", 1L, null, "demo", "test", "private");
            traces.finish(unknown, "failed", Map.of("cancelled", "true", "provider_error", "private"), 5, null);
            var missing = traces.get(7L, unknown);
            var observed = com.agenthub.platform.service.PlatformOverviewService.observations(jdbc, 7L);
            assertEquals(List.of(Map.of("kind", "model", "samples", 1L, "failed", 0L)), observed.get("calls"));
            assertEquals(List.of(), com.agenthub.platform.service.PlatformOverviewService.observations(jdbc, 8L).get("calls"));
            assertNull(missing.get("total_cost"));
            assertNull(missing.get("input_tokens"));
            assertNull(missing.get("provider_error_type"));
            assertEquals("cancelled", missing.get("status"));
            traces.capture(unknown, 7L, 2L, "private");
            assertThrows(NoSuchElementException.class, () -> traces.excerptFor(7, 2, unknown, true));
            traces.consent(7, 2, 1, true);
            UUID authorized = traces.start(7L, "authorized", 1L, null, "demo", "test", "private");
            traces.capture(authorized, 7L, 2L, "contact test@example.com");
            assertTrue(traces.canInspect(7,2,authorized,false));
            assertTrue(traces.canInspect(7,3,authorized,true));
            assertFalse(traces.canInspect(8,2,authorized,true));
            assertFalse(traces.canInspect(7,3,authorized,false));
            assertFalse(traces.visibleTrace(7,3,authorized,false).containsKey("spans"));
            assertTrue(traces.visibleList(7,3,false,100).stream().allMatch(row -> row.get("session_id") == null));
            assertTrue(traces.visibleTrace(7,2,authorized,false).containsKey("spans"));
            traces.finish(authorized, "success", Map.of(), 10, "password: private");
            assertEquals("contact [EMAIL]", traces.excerptFor(7, 2, authorized, false).get("request_summary"));
            assertEquals("[REDACTED]", traces.excerptFor(7, 3, authorized, true).get("response_summary"));
            assertThrows(NoSuchElementException.class, () -> traces.excerptFor(7, 3, authorized, false));
            assertThrows(NoSuchElementException.class, () -> traces.excerptFor(8, 2, authorized, true));
            assertFalse(traces.get(7L, authorized).toString().contains("contact"));
            traces.consent(7, 2, 1, false);
            assertEquals(0, jdbc.queryForObject("SELECT count(*) FROM trace_excerpt", Integer.class));
            assertEquals(4, jdbc.queryForObject("SELECT count(*) FROM trace_consent_audit", Integer.class));
            PythonAgentClient runtime = mock(PythonAgentClient.class);
            WorkflowFailureInjection injection = mock(WorkflowFailureInjection.class);
            WorkflowAutomationService service = new WorkflowAutomationService(jdbc, mapper, runtime, "http://localhost:1", "test", injection,
                    new WorkflowDefinitionSnapshot(jdbc, mapper, new com.agenthub.release.service.AgentVersionService(jdbc, mapper)),
                    new com.agenthub.observability.service.TraceService(jdbc, mapper));
            Map<String, Object> definition = Map.of("nodes", List.of(Map.of("id", "entry", "type", "entry"),
                    Map.of("id", "out", "type", "output", "inputRefs", List.of(Map.of("fromNodeId", "entry", "outputKey", "message")))));
            Long workflow = jdbc.queryForObject("INSERT INTO workspace_resource(tenant_id,resource_type,resource_key,name,config) VALUES (7,'workflow','test','test',?::jsonb) RETURNING id", Long.class, mapper.writeValueAsString(definition));
            try (var workers = java.util.concurrent.Executors.newFixedThreadPool(8)) {
                var start = new java.util.concurrent.CountDownLatch(1);
                List<java.util.concurrent.Callable<Long>> requests = new ArrayList<>();
                for (int i = 0; i < 8; i++) requests.add(() -> {
                    start.await();
                    return ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "concurrent-key").get("executionId")).longValue();
                });
                List<java.util.concurrent.Future<Long>> futures = requests.stream().map(workers::submit).toList();
                start.countDown();
                Set<Long> ids = new HashSet<>();
                for (var future : futures) ids.add(future.get());
                assertEquals(1, ids.size());
                assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workspace_execution WHERE idempotency_key='concurrent-key'", Integer.class));
                jdbc.update("UPDATE workspace_execution SET status='cancelled' WHERE id=?", ids.iterator().next());
            }
            long execution = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of("message", "artifact"), "success").get("executionId")).longValue();
            jdbc.update("UPDATE workspace_resource SET config='{}'::jsonb WHERE id=?", workflow);
            service.processQueuedExecutions();
            assertEquals("completed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, execution));
            assertEquals("artifact", jdbc.queryForObject("SELECT result->'steps'->1->'output'->>'message' FROM workspace_execution WHERE id=?", String.class, execution));
            assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=?", Integer.class, execution));
            assertEquals("artifact", jdbc.queryForObject("SELECT artifact->>'message' FROM workflow_node_run WHERE execution_id=? AND node_id='entry'", String.class, execution));
            jdbc.update("UPDATE workspace_execution SET status='queued',result=jsonb_set(result,'{steps}','[]'::jsonb),next_attempt_at=NOW() WHERE id=?", execution);
            jdbc.update("DELETE FROM workflow_execution_event WHERE execution_id=? AND node_id='out' AND event_type='node_completed'", execution);
            doThrow(new AssertionError("Completed top-level node was executed again")).when(injection).check("entry");
            service.processQueuedExecutions();
            assertEquals("completed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, execution));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=? AND node_id='entry'", Integer.class, execution));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_execution_event WHERE execution_id=? AND node_id='out' AND event_type='node_completed'", Integer.class, execution));
            reset(injection);
            Map<String, Object> failing = Map.of("nodes", List.of(Map.of("id", "a", "type", "unsupported", "agentId", 1), Map.of("id", "b", "type", "unsupported", "agentId", 2), Map.of("id", "c", "type", "unsupported", "agentId", 3)), "edges", List.of());
            jdbc.update("UPDATE workspace_resource SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(failing), workflow);
            var concurrentNodes = new java.util.concurrent.CountDownLatch(3);
            doAnswer(invocation -> {
                concurrentNodes.countDown();
                if (!concurrentNodes.await(10, java.util.concurrent.TimeUnit.SECONDS))
                    throw new AssertionError("Independent nodes did not run concurrently");
                throw new IllegalArgumentException("Injected parallel failure");
            }).when(injection).check(anyString());
            long failed = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "failure").get("executionId")).longValue();
            service.processQueuedExecutions();
            reset(injection);
            WorkflowDiagnosticsService diagnostics = new WorkflowDiagnosticsService(jdbc);
            Map<String, Object> report = diagnostics.get(7, failed);
            var summary = diagnostics.forUser(7, failed, 98765, false);
            assertEquals(true, summary.get("summaryOnly"));
            assertFalse(summary.containsKey("graph"));
            assertFalse(summary.toString().contains("upstreamInputSource"));
            assertTrue(diagnostics.forUser(7, failed, 2, false).containsKey("graph"));
            assertThrows(NoSuchElementException.class, () -> diagnostics.forUser(8, failed, 2, true));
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
            var siblings = List.of("a", "b", "c").stream().map(id -> Map.of("id", id, "type", "agent", "agentId", agent)).toList();
            jdbc.update("UPDATE workflow_template SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(Map.of("nodes", siblings, "edges", List.of())), template);
            var gate = new java.util.concurrent.CountDownLatch(3);
            doAnswer(call -> {
                gate.countDown();
                if (!gate.await(8, java.util.concurrent.TimeUnit.SECONDS)) throw new AssertionError("Nested agents ran serially");
                throw new IllegalArgumentException("Injected failure");
            }).when(injection).check(startsWith("sub/"));
            long parallel = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "nested-parallel").get("executionId")).longValue();
            service.processQueuedExecutions();
            assertEquals(3, jdbc.queryForObject("SELECT count(*) FROM workflow_node_run WHERE execution_id=? AND agent_id=? AND status='failed' AND error_type='VALIDATION_ERROR'", Integer.class, parallel, agent));
            verifyNoInteractions(runtime);
            reset(injection);
            jdbc.update("UPDATE workflow_template SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(childDefinition), template);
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
            assertEquals(1, jdbc.queryForObject("SELECT count(*) FROM workflow_node_run WHERE execution_id=? AND dispatch_id IS NOT NULL", Integer.class, frozen));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run n JOIN execution_trace t ON t.trace_id=n.trace_id WHERE n.execution_id=? AND n.node_id='sub/nested-agent' AND n.model='original-model' AND t.status='success'", Integer.class, frozen));
            assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM execution_span s JOIN execution_trace t ON s.trace_id=t.trace_id WHERE t.tenant_id=7 AND (s.input<>'{}'::jsonb OR s.output<>'{}'::jsonb)", Integer.class));
            assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_dependency WHERE execution_id=? AND from_node='entry' AND to_node='out'", Integer.class, execution));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_execution_event child JOIN workflow_execution_event parent ON child.parent_event_id=parent.id WHERE child.execution_id=? AND child.node_id='sub/nested-agent' AND child.event_type='node_started' AND parent.node_id='sub'", Integer.class, frozen));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_execution_event child JOIN workflow_execution_event cause ON child.causation_id=cause.id WHERE child.execution_id=? AND child.node_id='out' AND child.event_type='node_started' AND cause.node_id='entry' AND cause.event_type='node_completed'", Integer.class, execution));
            try (var writers = java.util.concurrent.Executors.newFixedThreadPool(4)) {
                List<java.util.concurrent.Callable<Integer>> tasks = new ArrayList<>();
                for (int i = 0; i < 24; i++) tasks.add(() -> jdbc.update("INSERT INTO workflow_execution_event(execution_id,event_type,payload) VALUES (?,'test_concurrent','{}'::jsonb)", frozen));
                for (var future : writers.invokeAll(tasks)) assertEquals(1, future.get());
            }
            assertEquals(jdbc.queryForObject("SELECT MAX(sequence) FROM workflow_execution_event WHERE execution_id=?", Long.class, frozen),
                    jdbc.queryForObject("SELECT COUNT(*) FROM workflow_execution_event WHERE execution_id=?", Long.class, frozen));
            Map<String, Object> timeline = diagnostics.get(7L, frozen);
            assertFalse(((List<?>) timeline.get("events")).isEmpty());
            Map<String, Object> recoverable = Map.of("nodes", List.of(Map.of("id", "entry", "type", "entry"),
                    Map.of("id", "out", "type", "output")));
            jdbc.update("UPDATE workflow_template SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(recoverable), template);
            doThrow(new IllegalStateException("test failure")).when(injection).check("sub/out");
            long recovering = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of("message", "persisted artifact"), "recovery").get("executionId")).longValue();
            service.processQueuedExecutions();
            assertEquals("failed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, recovering));
            assertEquals("persisted artifact", jdbc.queryForObject("SELECT artifact->>'message' FROM workflow_node_run WHERE execution_id=? AND node_id='sub/entry'", String.class, recovering));
            reset(injection);
            doThrow(new AssertionError("Completed child was executed again")).when(injection).check("sub/entry");
            jdbc.update("UPDATE workspace_execution SET status='queued',next_attempt_at=NOW() WHERE id=?", recovering);
            service.processQueuedExecutions();
            assertEquals("completed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, recovering));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=? AND node_id='sub/entry'", Integer.class, recovering));
            assertFalse(mapper.writeValueAsString(diagnostics.get(7L, recovering)).contains("persisted artifact"));
            Map<String, Object> approvalGraph = Map.of("nodes", List.of(Map.of("id", "broken", "type", "unsupported"),
                    Map.of("id", "approval", "type", "approval")), "edges", List.of());
            jdbc.update("UPDATE workspace_resource SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(approvalGraph), workflow);
            long approvalExecution = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "approval-failure").get("executionId")).longValue();
            service.processQueuedExecutions();
            assertEquals("waiting_for_approval", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, approvalExecution));
            jdbc.update("INSERT INTO workflow_execution_event(execution_id,node_id,event_type,payload) VALUES (?,'approval','approve','{}'::jsonb)", approvalExecution);
            jdbc.update("UPDATE workspace_execution SET status='queued',next_attempt_at=NOW() WHERE id=?", approvalExecution);
            service.processQueuedExecutions();
            assertEquals("failed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, approvalExecution));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=? AND node_id='broken'", Integer.class, approvalExecution));
            clearInvocations(runtime);
            jdbc.update("UPDATE workspace_resource SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(childDefinition), workflow);
            long crash = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "dispatch-crash").get("executionId")).longValue();
            jdbc.update("INSERT INTO workflow_node_run(execution_id,node_id,attempt,status,dispatch_id) VALUES (?,'nested-agent',1,'running',?)", crash, UUID.randomUUID());
            service.processQueuedExecutions();
            assertEquals("failed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, crash));
            assertTrue(mapper.writeValueAsString(diagnostics.get(7L, crash)).contains("\"requiresReconciliation\":true"));
            verifyNoInteractions(runtime);
            jdbc.update("INSERT INTO tool_definition(tenant_id,tool_name,tool_code,description,side_effect) VALUES (7,'read','read','Test read tool','NONE')");
            jdbc.update("INSERT INTO tool_definition(tenant_id,tool_name,tool_code,description,side_effect) VALUES (7,'sync','sync','Test sync tool','IDEMPOTENT')");
            Map<String, Object> toolDefinition = Map.of("nodes", List.of(Map.of("id", "sync", "type", "tool", "toolName", "sync"), Map.of("id", "read", "type", "tool", "toolName", "read", "sideEffect", "NON_IDEMPOTENT"),
                    Map.of("id", "send", "type", "tool", "toolName", "unregistered", "sideEffect", "NONE")), "edges", List.of());
            jdbc.update("UPDATE workspace_resource SET config=?::jsonb WHERE id=?", mapper.writeValueAsString(toolDefinition), workflow);
            doThrow(new java.util.concurrent.TimeoutException()).when(injection).check(anyString());
            long toolExecution = ((Number) service.enqueueManual(7L, 2L, workflow, Map.of(), "tools").get("executionId")).longValue();
            service.processQueuedExecutions();
            assertEquals("NONE", jdbc.queryForObject("SELECT DISTINCT side_effect FROM workflow_node_run WHERE execution_id=? AND node_id='read'", String.class, toolExecution));
            assertEquals("NON_IDEMPOTENT", jdbc.queryForObject("SELECT side_effect FROM workflow_node_run WHERE execution_id=? AND node_id='send'", String.class, toolExecution));
            assertEquals("failed", jdbc.queryForObject("SELECT status FROM workspace_execution WHERE id=?", String.class, toolExecution));
            assertEquals(3, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=? AND node_id='read'", Integer.class, toolExecution));
            assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=? AND node_id='send'", Integer.class, toolExecution));
            assertEquals(3, jdbc.queryForObject("SELECT COUNT(*) FROM workflow_node_run WHERE execution_id=? AND node_id='sync'", Integer.class, toolExecution));
        } finally {
            jdbc.execute("DROP SCHEMA IF EXISTS " + schema + " CASCADE");
        }
    }
}
