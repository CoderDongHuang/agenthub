package com.agenthub.workflow.service;

import com.agenthub.release.service.AgentVersionService;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class WorkflowDefinitionSnapshotTest {
    final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    final AgentVersionService versions = mock(AgentVersionService.class);
    final WorkflowDefinitionSnapshot snapshots = new WorkflowDefinitionSnapshot(jdbc, new ObjectMapper(), versions);

    @Test void capturesServerResolvedAgentVersionAndIgnoresCallerSuppliedSnapshot() {
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class))).thenReturn(1);
        when(versions.resolve(7L, 3L, "key")).thenReturn(new AgentVersionService.ResolvedVersion(11L, 4,
                Map.of("model", "frozen-model", "systemPrompt", ""), "published"));
        Map<String, Object> input = Map.of("nodes", List.of(Map.of("id", "a", "type", "agent", "agentId", 3,
                "agentSnapshot", Map.of("config", Map.of("model", "forged")))));
        var frozen = snapshots.capture(7L, input, "key");
        String json = frozen.toString();
        assertTrue(json.contains("frozen-model"));
        assertTrue(json.contains("version=4"));
        assertFalse(json.contains("forged"));
        assertTrue(input.toString().contains("forged"));
        verify(versions).resolve(7L, 3L, "key");
    }

    @Test void recursivelyCapturesTemplatesWithoutSharingMutableDefinitions() {
        when(jdbc.queryForList(anyString(), eq(String.class), any(Object[].class))).thenReturn(List.of(
                "{\"nodes\":[{\"id\":\"out\",\"type\":\"output\"}]}"));
        var result = snapshots.capture(7L, Map.of("nodes", List.of(Map.of("id", "sub", "type", "subflow", "templateId", 5))), "key");
        assertTrue(result.toString().contains("subflowSnapshot"));
        assertTrue(result.toString().contains("id=out"));
        verify(jdbc).queryForList(anyString(), eq(String.class), eq(7L), eq(5L));
    }

    @Test void rejectsRecursiveAndCrossTenantTemplates() {
        Map<String, Object> definition = Map.of("nodes", List.of(Map.of("id", "sub", "type", "subflow", "templateId", 5)));
        when(jdbc.queryForList(anyString(), eq(String.class), any(Object[].class))).thenReturn(List.of());
        assertThrows(NoSuchElementException.class, () -> snapshots.capture(7L, definition, "key"));
        when(jdbc.queryForList(anyString(), eq(String.class), any(Object[].class))).thenReturn(List.of(
                "{\"nodes\":[{\"id\":\"sub\",\"type\":\"subflow\",\"templateId\":5}]}"));
        assertThrows(IllegalArgumentException.class, () -> snapshots.capture(7L, definition, "key"));
    }

    @Test void unpublishedAgentsCannotBeFrozen() {
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class))).thenReturn(0);
        assertThrows(IllegalArgumentException.class, () -> snapshots.capture(7L,
                Map.of("nodes", List.of(Map.of("id", "a", "type", "agent", "agentId", 3))), "key"));
        verifyNoInteractions(versions);
    }
}
