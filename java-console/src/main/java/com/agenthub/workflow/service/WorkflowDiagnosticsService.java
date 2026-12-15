package com.agenthub.workflow.service;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import java.util.*;

@Service
public class WorkflowDiagnosticsService {
    private static final com.fasterxml.jackson.databind.ObjectMapper MAPPER = new com.fasterxml.jackson.databind.ObjectMapper();
    private final JdbcTemplate jdbc;
    public WorkflowDiagnosticsService(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    private record Rule(String id, String error, String node, Boolean pending, String constraint, String action) {
        boolean matches(Map<String, Object> run) {
            return (error == null || error.equals(run.get("errorType"))) && (node == null || node.equals(run.get("nodeType")))
                    && (pending == null || pending.equals(run.get("requiresReconciliation")));
        }
    }
    private static final List<Rule> RULES = loadRules();
    private static List<Rule> loadRules() {
        try (var stream = WorkflowDiagnosticsService.class.getResourceAsStream("/diagnosis_rules.json")) {
            return List.of(MAPPER.readValue(stream, Rule[].class));
        } catch (java.io.IOException e) { throw new ExceptionInInitializerError(e); }
    }

    public Map<String, Object> forUser(long tenant, long execution, long actor, boolean admin) {
        if (admin || Boolean.TRUE.equals(jdbc.queryForObject("""
                SELECT EXISTS(SELECT 1 FROM workspace_execution e JOIN workspace_resource r ON e.resource_id=r.id
                WHERE e.id=? AND e.tenant_id=? AND r.tenant_id=? AND (e.created_by=? OR r.created_by=?))
                """, Boolean.class, execution, tenant, tenant, actor, actor))) return get(tenant, execution);
        var rows = jdbc.queryForList("SELECT status FROM workspace_execution WHERE tenant_id=? AND id=?", tenant, execution);
        if (rows.isEmpty()) throw new NoSuchElementException("Execution not found");
        var runs = jdbc.queryForList("""
                SELECT DISTINCT ON (node_id) node_id AS "nodeId",agent_id AS "agentId",recorded_at AS timestamp,status,attempt,
                  CASE WHEN status='failed' THEN COALESCE(error_type,'UNKNOWN') END AS "errorType"
                FROM workflow_node_run WHERE execution_id=? ORDER BY node_id,attempt DESC
                """, execution);
        return Map.of("executionId", execution, "status", rows.getFirst().get("status"), "summaryOnly", true,
                "nodeRuns", runs, "failures", currentFailures(runs), "missingFields", runs.isEmpty() ? List.of("nodeRuns") : List.of());
    }

    public Map<String, Object> get(long tenantId, long executionId) {
        List<Map<String, Object>> executions = jdbc.queryForList(
                "SELECT id,status,created_by,started_at,completed_at,definition_snapshot->>'snapshotVersion' AS snapshot_version,definition_snapshot::text AS snapshot FROM workspace_execution WHERE id=? AND tenant_id=?", executionId, tenantId);
        if (executions.isEmpty()) throw new NoSuchElementException("Execution not found");
        Map<String, String> types = new HashMap<>();
        try {
            collectTypes(MAPPER.readTree(String.valueOf(executions.getFirst().get("snapshot"))), "", types);
        } catch (java.io.IOException ignored) { /* snapshotGraph reports malformed definitions */ }
        List<Map<String, Object>> runs = jdbc.queryForList("""
                SELECT run.execution_id AS "executionId",run.node_id AS "nodeId",run.agent_id AS "agentId",
                       run.status,run.error_type AS "errorType",run.attempt,run.recorded_at AS timestamp,
                       run.trace_id AS "traceId",run.agent_version_id AS "agentVersionId",run.agent_version AS "agentVersion",run.model,
                       run.side_effect AS "sideEffect",
                       run.dispatch_id AS "dispatchId",run.reconciliation,
                       (run.dispatch_id IS NOT NULL AND run.reconciliation IS NULL AND run.status<>'completed'
                        AND execution.status='failed') AS "requiresReconciliation",
                       run.upstream_input_source::text AS "upstreamInputSource"
                FROM workflow_node_run run JOIN workspace_execution execution ON execution.id=run.execution_id
                WHERE execution.id=? AND execution.tenant_id=? ORDER BY run.recorded_at,run.node_id,run.attempt
                """, executionId, tenantId).stream().map(row -> {
                    var typed = new LinkedHashMap<>(row);
                    typed.put("nodeType", types.getOrDefault(String.valueOf(row.get("nodeId")), "UNKNOWN"));
                    return normalize(typed);
                }).toList();
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("executionId", executionId);
        result.put("status", executions.getFirst().get("status"));
        // See docs/status-contract.md. Only project safe snapshot metadata.
        result.put("initiatorId", executions.getFirst().get("created_by"));
        result.put("startedAt", executions.getFirst().get("started_at"));
        result.put("completedAt", executions.getFirst().get("completed_at"));
        result.put("snapshotVersion", executions.getFirst().get("snapshot_version"));
        result.put("graph", snapshotGraph(executions.getFirst().get("snapshot")));
        result.put("nodeRuns", runs);
        result.put("failures", currentFailures(runs));
        result.put("events", jdbc.queryForList("SELECT id,sequence,node_id AS \"nodeId\",event_type AS \"eventType\",created_at AS timestamp," +
                "parent_event_id AS \"parentEventId\",causation_id AS \"causationId\" FROM workflow_execution_event WHERE execution_id=? ORDER BY sequence", executionId));
        result.put("dependencies", jdbc.queryForList("SELECT from_node AS \"fromNodeId\",to_node AS \"toNodeId\",dependency_type AS type,input_ref::text AS \"inputRef\" " +
                "FROM workflow_node_dependency WHERE execution_id=? ORDER BY id", executionId));
        result.put("missingFields", runs.isEmpty() ? List.of("nodeRuns") : List.of());
        if (runs.isEmpty()) result.put("errorType", "UNKNOWN");
        return result;
    }

    private static void collectTypes(com.fasterxml.jackson.databind.JsonNode graph, String prefix, Map<String, String> types) {
        for (var node : graph.path("nodes")) {
            String path = prefix + node.path("id").asText();
            types.put(path, node.path("type").asText("UNKNOWN"));
            if (node.has("subflowSnapshot")) collectTypes(node.path("subflowSnapshot"), path + "/", types);
        }
    }

    static Map<String, Object> normalize(Map<String, Object> row) {
        Map<String, Object> result = new LinkedHashMap<>(row);
        List<String> missing = new ArrayList<>();
        for (String key : List.of("executionId", "nodeId", "status", "attempt", "timestamp")) {
            if (row.get(key) == null || String.valueOf(row.get(key)).isBlank()) missing.add(key);
        }
        if ("agent".equals(row.get("nodeType")) && row.get("agentId") == null) missing.add("agentId");
        if ("failed".equals(row.get("status")) && (row.get("errorType") == null || row.get("errorType").toString().isBlank())) missing.add("errorType");
        if (!missing.isEmpty()) result.put("errorType", "UNKNOWN");
        result.put("missingFields", missing);
        boolean safe = "NONE".equals(row.get("sideEffect")) || "IDEMPOTENT".equals(row.get("sideEffect"));
        result.put("automaticRetryEnabled", safe);
        result.put("automaticRetryErrorTypes", safe ? List.of("TIMEOUT") : List.of());
        result.put("maxAttemptsPerRun", safe ? 3 : 1);
        result.put("manualRetryRequiresSideEffectConfirmation", true);
        if (Boolean.TRUE.equals(row.get("requiresReconciliation"))) {
            result.put("status", "failed");
            result.put("errorType", "UNKNOWN");
        }
        if ("failed".equals(result.get("status"))) {
            String type = String.valueOf(result.getOrDefault("errorType", "UNKNOWN"));
            Rule rule = RULES.stream().filter(r -> r.matches(result)).findFirst().orElseThrow();
            result.put("ruleId", rule.id());
            result.put("constraintViolated", rule.constraint());
            result.put("evidence", Map.of("errorType", type, "basis", "recorded_error_classification"));
            result.put("suggestedAction", rule.action());
        }
        return result;
    }

    static Map<String, Object> snapshotGraph(Object raw) {
        try {
            Map<String, Object> definition = MAPPER.readValue(String.valueOf(raw), new com.fasterxml.jackson.core.type.TypeReference<>() {});
            WorkflowGraph graph = new WorkflowGraph(definition);
            List<Map<String, Object>> nodes = graph.nodes.stream().map(node -> {
                Map<String, Object> safe = new LinkedHashMap<>();
                for (String key : List.of("id", "type", "title", "x", "y"))
                    if (node.containsKey(key)) safe.put(key, node.get(key));
                safe.put("inputRefs", WorkflowGraph.maps(node.get("inputRefs")).stream().map(ref ->
                        Map.of("fromNodeId", ref.get("fromNodeId"), "outputKey", ref.get("outputKey"))).toList());
                return safe;
            }).toList();
            return Map.of("nodes", nodes, "edges", graph.edges.stream().map(edge ->
                    Map.of("source", edge.source(), "target", edge.target(), "condition", edge.condition())).toList(), "missingFields", List.of());
        } catch (Exception exception) {
            return Map.of("nodes", List.of(), "edges", List.of(), "missingFields", List.of("definitionSnapshot"));
        }
    }

    static List<Map<String, Object>> currentFailures(List<Map<String, Object>> runs) {
        Map<Object, Map<String, Object>> latest = new LinkedHashMap<>();
        for (Map<String, Object> run : runs) {
            Map<String, Object> previous = latest.get(run.get("nodeId"));
            int attempt = run.get("attempt") instanceof Number n ? n.intValue() : 0;
            int priorAttempt = previous != null && previous.get("attempt") instanceof Number n ? n.intValue() : 0;
            if (previous == null || attempt >= priorAttempt) latest.put(run.get("nodeId"), run);
        }
        return latest.values().stream().filter(run -> "failed".equals(run.get("status"))).toList();
    }
}
