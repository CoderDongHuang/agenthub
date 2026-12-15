package com.agenthub.workflow.service;

import com.agenthub.grpc.PythonAgentClient;
import com.agenthub.grpc.stub.ExecutionRequest;
import com.agenthub.grpc.stub.ExecutionResponse;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import java.util.*;
import java.util.function.Consumer;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class WorkflowAutomationServiceTest {
    final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    final PythonAgentClient runtime = mock(PythonAgentClient.class);
    final ObjectMapper mapper = new ObjectMapper();
    final WorkflowFailureInjection injection = mock(WorkflowFailureInjection.class);
    final WorkflowDefinitionSnapshot snapshots = mock(WorkflowDefinitionSnapshot.class);
    final com.agenthub.observability.service.TraceService traces = mock(com.agenthub.observability.service.TraceService.class);
    final WorkflowAutomationService service = new WorkflowAutomationService(jdbc, mapper, runtime, "http://localhost:1", "test", injection, snapshots, traces);
    final List<List<Object>> writes = new ArrayList<>();

    void prepare(Map<String, Object> definition, List<Map<String, Object>> steps) throws Exception {
        when(traces.start(anyLong(), anyString(), anyLong(), nullable(Long.class), anyString(), anyString(), isNull())).thenReturn(UUID.randomUUID());
        when(jdbc.queryForList(anyString(), eq(Long.class), any(Object[].class))).thenReturn(List.of(9L));
        when(jdbc.queryForMap(anyString(), any(Object[].class))).thenReturn(Map.of(
                "tenant_id", 7L, "created_by", 2L, "workflow_id", 4L, "workflow_name", "test",
                "input", mapper.writeValueAsString(Map.of("message", "original")),
                "result", mapper.writeValueAsString(Map.of("steps", steps)), "config", mapper.writeValueAsString(definition),
                "current_step", 0, "attempt_count", 1));
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class))).thenReturn(1);
        when(jdbc.update(anyString(), any(Object[].class))).thenAnswer(invocation -> {
            writes.add(Arrays.asList(invocation.getArguments()));
            return 1;
        });
    }

    @Test void workerHandsAgentOutputToNextAgentAndHonorsSavedOrder() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "b", "type", "agent", "agentId", 2,
                "agentSnapshot", Map.of("version", 3, "config", Map.of("model", "frozen")),
                "inputRefs", List.of(Map.of("fromNodeId", "a", "outputKey", "result"))),
                Map.of("id", "a", "type", "agent", "agentId", 1, "agentSnapshot", Map.of("version", 2, "config", Map.of("model", "frozen")))), "edges", List.of(Map.of("source", "a", "target", "b"))), List.of());
        List<ExecutionRequest> requests = new ArrayList<>();
        doAnswer(invocation -> {
            ExecutionRequest request = invocation.getArgument(0);
            requests.add(request);
            Consumer<ExecutionResponse> response = invocation.getArgument(1);
            response.accept(ExecutionResponse.newBuilder().setType(ExecutionResponse.Type.TEXT).setContent("artifact-" + request.getAgentId()).build());
            return null;
        }).when(runtime).executeAgent(any(), any(), any(), any());
        service.processQueuedExecutions();
        assertEquals(2, requests.size());
        assertEquals("1", requests.getFirst().getAgentId());
        assertEquals("2", requests.getFirst().getVariablesOrThrow("agent_version"));
        assertTrue(requests.getFirst().getVariablesOrThrow("agent_snapshot").contains("frozen"));
        assertDoesNotThrow(() -> UUID.fromString(requests.getFirst().getVariablesOrThrow("trace_id")));
        verify(traces, times(2)).complete(any(), eq("success"), eq(0), eq(0), isNull(), anyLong(), isNull());
        assertTrue(requests.get(1).getMessage().contains("artifact-1"));
        assertFalse(requests.get(1).getMessage().contains("original"));
        assertTrue(writes.stream().anyMatch(write -> write.getFirst().toString().startsWith("UPDATE workspace_execution SET status=?") && "completed".equals(write.get(1))));
    }

    @Test void recordsAllIndependentFailuresWithNodeIdentityAndNeverCallsRuntime() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "a", "type", "unsupported", "agentId", 1),
                Map.of("id", "b", "type", "unsupported", "agentId", 2),
                Map.of("id", "c", "type", "unsupported", "agentId", 3)), "edges", List.of()), List.of());
        service.processQueuedExecutions();
        List<List<Object>> errors = writes.stream().filter(write -> write.getFirst().toString().startsWith("INSERT INTO workflow_execution_event") && "execution_error".equals(write.get(3))).toList();
        assertEquals(3, errors.size());
        for (List<Object> error : errors) {
            Map<?, ?> payload = mapper.readValue(error.get(4).toString(), Map.class);
            assertEquals(error.get(2), payload.get("nodeId"));
            assertEquals("VALIDATION_ERROR", payload.get("errorType"));
            assertNotNull(payload.get("agentId"));
            assertNotNull(payload.get("timestamp"));
            assertEquals(1, payload.get("attempt"));
        }
        assertEquals(3, writes.stream().filter(write -> write.getFirst().toString().startsWith("INSERT INTO workflow_node_run") && "failed".equals(write.get(4))).count());
        verifyNoInteractions(runtime);
    }

    @Test void retriesDoNotExecuteCompletedNodesAgain() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "a", "type", "agent", "agentId", 1),
                Map.of("id", "b", "type", "output", "inputRefs", List.of(Map.of("fromNodeId", "a", "outputKey", "result"))))),
                List.of(Map.of("nodeId", "a", "status", "completed", "output", "saved")));
        service.processQueuedExecutions();
        verifyNoInteractions(runtime);
        assertTrue(writes.stream().anyMatch(write -> write.getFirst().toString().startsWith("UPDATE workspace_execution SET status=?") && write.get(2).toString().contains("saved")));
    }

    @Test void retriesReuseCompletedChildArtifactsWithoutCallingAgent() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "sub", "type", "subflow", "templateId", 1,
                "subflowSnapshot", Map.of("nodes", List.of(Map.of("id", "agent", "type", "agent", "agentId", 1),
                        Map.of("id", "out", "type", "output", "inputRefs", List.of(Map.of("fromNodeId", "agent", "outputKey", "result")))))))), List.of());
        when(jdbc.queryForList(contains("SELECT artifact::text"), eq(9L), eq("sub/agent")))
                .thenReturn(List.of(Map.of("artifact", "{\"result\":\"saved child output\"}")));
        service.processQueuedExecutions();
        verifyNoInteractions(runtime);
        assertTrue(writes.stream().anyMatch(write -> write.getFirst().toString().startsWith("UPDATE workspace_execution SET status=?")
                && "completed".equals(write.get(1)) && write.get(2).toString().contains("saved child output")));
        assertFalse(writes.stream().anyMatch(write -> write.getFirst().toString().startsWith("INSERT INTO workflow_node_run") && "sub/agent".equals(write.get(2))));
    }

    @Test void classifiesCausesWithoutGuessingRootCause() {
        assertEquals("TIMEOUT", WorkflowAutomationService.errorType(new IllegalStateException(new java.util.concurrent.TimeoutException()), "agent"));
        assertEquals("DEPENDENCY_MISSING", WorkflowAutomationService.errorType(new WorkflowGraph.DependencyMissingException("missing"), "agent"));
        assertEquals("POLICY_REJECTED", WorkflowAutomationService.errorType(new SecurityException(), "tool"));
        assertEquals("TOOL_ERROR", WorkflowAutomationService.errorType(new IllegalStateException(), "tool"));
        assertEquals("UNKNOWN", WorkflowAutomationService.errorType(new IllegalStateException(), "agent"));
    }

    @Test void runtimeFailureClosesLinkedTraceAndKeepsToolSpansContentFree() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "a", "type", "agent", "agentId", 1,
                "agentSnapshot", Map.of("version", 2, "config", Map.of("model", "frozen"))))), List.of());
        doAnswer(invocation -> {
            Consumer<ExecutionResponse> response = invocation.getArgument(1);
            response.accept(ExecutionResponse.newBuilder().setType(ExecutionResponse.Type.TOOL_START).setToolName("lookup").build());
            response.accept(ExecutionResponse.newBuilder().setType(ExecutionResponse.Type.TOOL_END).setToolName("lookup").setContent("private customer data").build());
            response.accept(ExecutionResponse.newBuilder().setType(ExecutionResponse.Type.ERROR).setContent("password=private").build());
            return null;
        }).when(runtime).executeAgent(any(), any(), any(), any());
        service.processQueuedExecutions();
        verify(traces).addSpan(any(), eq("tool"), eq("lookup"), eq("completed"), eq(Map.of()), eq(Map.of()), eq(Map.of()), anyLong());
        verify(traces).complete(any(), eq("failed"), eq(0), eq(0), isNull(), anyLong(), isNull());
        assertFalse(writes.toString().contains("password=private"));
        assertTrue(writes.stream().anyMatch(write -> write.getFirst().toString().startsWith("UPDATE workflow_node_run SET trace_id=")));
    }

    @Test void legacyAgentExecutionWithoutSnapshotFailsBeforeCallingRuntime() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "a", "type", "agent", "agentId", 1))), List.of());
        service.processQueuedExecutions();
        verifyNoInteractions(runtime);
        assertTrue(writes.stream().anyMatch(write -> write.getFirst().toString().startsWith("INSERT INTO workflow_node_run") && "DEPENDENCY_MISSING".equals(write.get(5))));
    }

    @Test void failureInjectionInterceptsBeforeAnyAgentOrExternalToolCall() throws Exception {
        prepare(Map.of("nodes", List.of(Map.of("id", "a", "type", "agent", "agentId", 1), Map.of("id", "b", "type", "tool", "toolName", "send_payment")), "edges", List.of()), List.of());
        doThrow(new java.util.concurrent.TimeoutException()).when(injection).check(anyString());
        service.processQueuedExecutions();
        verifyNoInteractions(runtime);
        assertEquals(2, writes.stream().filter(write -> write.getFirst().toString().startsWith("INSERT INTO workflow_node_run") && "TIMEOUT".equals(write.get(5))).count());
    }
}
