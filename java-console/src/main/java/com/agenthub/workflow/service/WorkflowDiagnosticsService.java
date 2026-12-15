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
                  execution_id AS "executionId",error_type AS "errorType"
                FROM workflow_node_run WHERE execution_id=? ORDER BY node_id,attempt DESC
                """, execution).stream().map(row -> {
                    var safe = normalize(row);
                    safe.keySet().retainAll(Set.of("nodeId","agentId","status","attempt","timestamp","errorType","missingFields"));
                    return safe;
                }).toList();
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
                "payload->>'agentId' AS \"agentId\",payload->>'errorType' AS \"errorType\",parent_event_id AS \"parentEventId\",causation_id AS \"causationId\" FROM workflow_execution_event WHERE execution_id=? ORDER BY sequence", executionId)
                .stream().map(row -> normalizeEvent(row, types.get(row.get("nodeId")))).toList());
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

    private static final Set<String> ERRORS = Set.of("TIMEOUT", "TOOL_ERROR", "VALIDATION_ERROR", "DEPENDENCY_MISSING", "POLICY_REJECTED", "UNKNOWN");

    static Map<String,Object> normalizeEvent(Map<String,Object> row, String nodeType) {
        var event = new LinkedHashMap<>(row);
        var missing = new ArrayList<String>();
        for (String key : List.of("id", "sequence", "timestamp", "eventType")) {
            if (row.get(key) == null || row.get(key).toString().isBlank()) missing.add(key);
        }
        if (!String.valueOf(row.get("agentId")).matches("[0-9]{1,19}")) event.remove("agentId");
        if ("execution_error".equals(row.get("eventType"))) {
            if (row.get("nodeId") == null || row.get("nodeId").toString().isBlank()) missing.add("nodeId");
            if ((nodeType == null || "agent".equals(nodeType)) && !event.containsKey("agentId")) missing.add("agentId");
            if (!ERRORS.contains(String.valueOf(row.get("errorType")))) missing.add("errorType");
        } else event.remove("errorType");
        if (!missing.isEmpty()) event.put("errorType", "UNKNOWN");
        event.put("missingFields", missing);
        return event;
    }

    static Map<String, Object> normalize(Map<String, Object> row) {
        Map<String, Object> result = new LinkedHashMap<>(row);
        List<String> missing = new ArrayList<>();
        for (String key : List.of("executionId", "nodeId", "status", "attempt", "timestamp")) {
            if (row.get(key) == null || String.valueOf(row.get(key)).isBlank()) missing.add(key);
        }
        if ("agent".equals(row.get("nodeType")) && row.get("agentId") == null) missing.add("agentId");
        if (missing.contains("status")) result.put("status", "UNKNOWN");
        if ("failed".equals(row.get("status")) && !ERRORS.contains(String.valueOf(row.get("errorType")))) missing.add("errorType");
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
            return projectGraph(definition, "", 0);
        } catch (Exception exception) {
            return Map.of("nodes", List.of(), "edges", List.of(), "missingFields", List.of("definitionSnapshot"));
        }
    }

    private static Map<String,Object> projectGraph(Map<String,Object> definition, String prefix, int depth) {
        if (depth > 5) throw new IllegalArgumentException("Invalid subflow depth");
        WorkflowGraph graph = new WorkflowGraph(definition);
        List<Map<String,Object>> nodes = new ArrayList<>();
        for (var node : graph.nodes) {
            var safe = new LinkedHashMap<String,Object>();
            String id = prefix + node.get("id");
            safe.put("id", id);
            for (String key : List.of("type", "title", "x", "y"))
                if (node.get(key) instanceof String || node.get(key) instanceof Number) safe.put(key, node.get(key));
            safe.put("inputRefs", WorkflowGraph.maps(node.get("inputRefs")).stream().map(ref ->
                    Map.of("fromNodeId", prefix + ref.get("fromNodeId"), "outputKey", String.valueOf(ref.get("outputKey")))).toList());
            if ("subflow".equals(node.get("type"))) {
                try { safe.put("childGraph", projectGraph(WorkflowGraph.map(node.get("subflowSnapshot")), id + "/", depth + 1)); }
                catch (IllegalArgumentException ex) { safe.put("missingFields", List.of("subflowSnapshot")); }
            }
            nodes.add(safe);
        }
        return Map.of("nodes", nodes, "edges", graph.edges.stream().map(edge -> Map.of("source", prefix + edge.source(),
                "target", prefix + edge.target(), "condition", edge.condition())).toList(), "missingFields", List.of());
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
