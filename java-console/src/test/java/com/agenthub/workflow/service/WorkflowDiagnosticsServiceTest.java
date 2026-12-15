package com.agenthub.workflow.service;

import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class WorkflowDiagnosticsServiceTest {
    @Test void nestedProjectionScopesEdgesWithoutExposingConfiguration() {
        var graph = WorkflowDiagnosticsService.snapshotGraph("""
                {"nodes":[{"id":"sub","type":"subflow","subflowSnapshot":{"nodes":[{"id":"a","type":"entry"},
                {"id":"b","type":"agent","prompt":"private","inputRefs":[{"fromNodeId":"a","outputKey":"message"}]}]}}]}
                """);
        assertTrue(graph.toString().contains("fromNodeId=sub/a"));
        assertTrue(graph.toString().contains("target=sub/b"));
        assertFalse(graph.toString().contains("private"));
    }

    @Test void incompleteFailureEventsIdentifyMissingFields() {
        var event = WorkflowDiagnosticsService.normalizeEvent(Map.of("eventType", "execution_error", "errorType", "private"), "agent");
        assertEquals("UNKNOWN", event.get("errorType"));
        assertTrue(((List<?>) event.get("missingFields")).containsAll(List.of("nodeId","agentId","errorType","timestamp","sequence")));
    }
    @Test void selectsSpecificRuleAndPrioritizesUncertainDispatch() {
        var row = new HashMap<String, Object>(Map.of("nodeId", "a", "nodeType", "agent", "agentId", 7,
                "executionId", 1, "attempt", 1, "timestamp", "now", "status", "failed", "errorType", "TIMEOUT"));
        assertEquals("agent_deadline", WorkflowDiagnosticsService.normalize(row).get("constraintViolated"));
        row.put("requiresReconciliation", true);
        assertEquals("workflow.dispatch.uncertain", WorkflowDiagnosticsService.normalize(row).get("ruleId"));
    }
    @Test void returnsEveryFailureWithoutInputOrOutputContent() {
        JdbcTemplate jdbc = mock(JdbcTemplate.class);
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(List.of(Map.of("status", "failed")),
                List.of(Map.of("nodeId", "a", "status", "failed"), Map.of("nodeId", "b", "status", "failed"), Map.of("nodeId", "c", "status", "failed")));
        Map<String, Object> result = new WorkflowDiagnosticsService(jdbc).get(7, 9);
        assertEquals(3, ((List<?>) result.get("failures")).size());
        assertFalse(result.toString().contains("output="));
        verify(jdbc).queryForList(contains("execution.tenant_id=?"), eq(9L), eq(7L));
    }

    @Test void incompleteRecordsExposeUnknownAndMissingFields() {
        Map<String, Object> result = WorkflowDiagnosticsService.normalize(Map.of("nodeId", "a", "status", "failed"));
        assertEquals("UNKNOWN", result.get("errorType"));
        assertTrue(((List<?>) result.get("missingFields")).containsAll(List.of("executionId", "attempt", "timestamp", "errorType")));
    }

    @Test void snapshotGraphContainsOnlyDisplayFieldsAndNeverAgentConfiguration() {
        var graph = WorkflowDiagnosticsService.snapshotGraph("{\"nodes\":[{\"id\":\"old\",\"type\":\"agent\",\"prompt\":\"private\",\"agentSnapshot\":{\"config\":{\"systemPrompt\":\"secret\"}}}]}");
        assertTrue(graph.toString().contains("old"));
        assertFalse(graph.toString().contains("private"));
        assertFalse(graph.toString().contains("secret"));
        assertEquals(List.of("definitionSnapshot"), WorkflowDiagnosticsService.snapshotGraph(null).get("missingFields"));
    }

    @Test void crossTenantExecutionIsNotVisible() {
        JdbcTemplate jdbc = mock(JdbcTemplate.class);
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(List.of());
        assertThrows(NoSuchElementException.class, () -> new WorkflowDiagnosticsService(jdbc).get(8, 9));
        verify(jdbc, times(1)).queryForList(anyString(), any(Object[].class));
    }

    @Test void retrySuccessRemovesHistoricalFailureFromCurrentFailures() {
        List<Map<String, Object>> runs = List.of(
                Map.of("nodeId", "a", "status", "failed", "attempt", 1),
                Map.of("nodeId", "b", "status", "failed", "attempt", 1),
                Map.of("nodeId", "a", "status", "completed", "attempt", 2));
        assertEquals(List.of(runs.get(1)), WorkflowDiagnosticsService.currentFailures(runs));
    }

    @Test void recommendationsStateEvidenceWithoutClaimingRootCause() {
        Map<String, Object> run = WorkflowDiagnosticsService.normalize(Map.of("nodeId", "a", "status", "failed", "errorType", "TIMEOUT",
                "executionId", 1, "attempt", 1, "timestamp", "2026-12-15T00:00:00Z"));
        assertEquals("workflow.error.timeout", run.get("ruleId"));
        assertTrue(run.get("suggestedAction").toString().contains("side effects"));
        assertEquals("recorded_error_classification", ((Map<?, ?>) run.get("evidence")).get("basis"));
    }
}
