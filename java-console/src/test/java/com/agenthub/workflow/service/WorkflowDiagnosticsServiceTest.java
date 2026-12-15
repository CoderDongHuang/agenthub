package com.agenthub.workflow.service;

import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class WorkflowDiagnosticsServiceTest {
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

    @Test void crossTenantExecutionIsNotVisible() {
        JdbcTemplate jdbc = mock(JdbcTemplate.class);
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(List.of());
        assertThrows(NoSuchElementException.class, () -> new WorkflowDiagnosticsService(jdbc).get(8, 9));
        verify(jdbc, times(1)).queryForList(anyString(), any(Object[].class));
    }
}
