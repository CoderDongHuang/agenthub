package com.agenthub.workflow.service;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import java.util.*;

@Service
public class WorkflowDiagnosticsService {
    private final JdbcTemplate jdbc;
    public WorkflowDiagnosticsService(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    public Map<String, Object> get(long tenantId, long executionId) {
        List<Map<String, Object>> executions = jdbc.queryForList(
                "SELECT id,status FROM workspace_execution WHERE id=? AND tenant_id=?", executionId, tenantId);
        if (executions.isEmpty()) throw new NoSuchElementException("Execution not found");
        List<Map<String, Object>> runs = jdbc.queryForList("""
                SELECT run.execution_id AS "executionId",run.node_id AS "nodeId",run.agent_id AS "agentId",
                       run.status,run.error_type AS "errorType",run.attempt,run.recorded_at AS timestamp,
                       run.upstream_input_source::text AS "upstreamInputSource"
                FROM workflow_node_run run JOIN workspace_execution execution ON execution.id=run.execution_id
                WHERE execution.id=? AND execution.tenant_id=? ORDER BY run.recorded_at,run.node_id,run.attempt
                """, executionId, tenantId).stream().map(WorkflowDiagnosticsService::normalize).toList();
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("executionId", executionId);
        result.put("status", executions.getFirst().get("status"));
        result.put("nodeRuns", runs);
        result.put("failures", runs.stream().filter(run -> "failed".equals(run.get("status"))).toList());
        result.put("missingFields", runs.isEmpty() ? List.of("nodeRuns") : List.of());
        if (runs.isEmpty()) result.put("errorType", "UNKNOWN");
        return result;
    }

    static Map<String, Object> normalize(Map<String, Object> row) {
        Map<String, Object> result = new LinkedHashMap<>(row);
        List<String> missing = new ArrayList<>();
        for (String key : List.of("executionId", "nodeId", "status", "attempt", "timestamp")) {
            if (row.get(key) == null || String.valueOf(row.get(key)).isBlank()) missing.add(key);
        }
        if ("failed".equals(row.get("status")) && row.get("errorType") == null) missing.add("errorType");
        if (!missing.isEmpty()) result.put("errorType", "UNKNOWN");
        result.put("missingFields", missing);
        return result;
    }
}
