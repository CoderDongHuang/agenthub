package com.agenthub.workflow.service;

import com.agenthub.release.service.AgentVersionService;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import java.util.*;

@Component
public class WorkflowDefinitionSnapshot {
    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final AgentVersionService versions;

    public WorkflowDefinitionSnapshot(JdbcTemplate jdbc, ObjectMapper mapper, AgentVersionService versions) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.versions = versions;
    }

    public Map<String, Object> capture(long tenantId, Map<String, Object> definition, String routingKey) {
        return capture(tenantId, definition, routingKey, new HashSet<>(), new HashSet<>(), 0, "");
    }

    private Map<String, Object> capture(long tenantId, Map<String, Object> definition, String routingKey,
                                        Set<Long> ancestors, Set<String> nodePaths, int depth, String prefix) {
        if (depth > 5) throw new IllegalArgumentException("Subflow nesting exceeds five levels");
        Map<String, Object> frozen = mapper.convertValue(definition, new TypeReference<>() {});
        WorkflowGraph graph = new WorkflowGraph(frozen);
        for (Map<String, Object> node : graph.nodes) {
            String path = prefix + node.get("id");
            if (path.length() > 100) throw new IllegalArgumentException("Nested node paths must be at most 100 characters");
            if (!nodePaths.add(path)) throw new IllegalArgumentException("Nested node paths must be unique");
            if (depth > 0 && "approval".equals(node.get("type")))
                throw new IllegalArgumentException("Approval nodes in subflows must be promoted to the parent workflow");
            node.remove("agentSnapshot");
            node.remove("subflowSnapshot");
            node.put("sideEffect", "NON_IDEMPOTENT");
            if (Set.of("entry", "output", "branch", "approval").contains(String.valueOf(node.get("type"))))
                node.put("sideEffect", "NONE");
            if ("tool".equals(node.get("type"))) {
                String toolCode = String.valueOf(node.getOrDefault("toolName", node.getOrDefault("toolCode", node.getOrDefault("detail", ""))));
                List<String> policies = jdbc.queryForList("SELECT side_effect FROM tool_definition WHERE tool_code=? AND tenant_id IN (?,0) " +
                        "AND status='active' ORDER BY CASE WHEN tenant_id=? THEN 0 ELSE 1 END LIMIT 1", String.class, toolCode, tenantId, tenantId);
                if (!policies.isEmpty()) node.put("sideEffect", policies.getFirst());
            }
            if ("agent".equals(node.get("type"))) {
                long agentId = id(node.get("agentId"), "agentId");
                Integer count = jdbc.queryForObject("SELECT COUNT(*) FROM agent_definition WHERE id=? AND tenant_id=? AND status='published'",
                        Integer.class, agentId, tenantId);
                if (count == null || count == 0) throw new IllegalArgumentException("Agent is not published for this tenant");
                var version = versions.resolve(tenantId, agentId, routingKey);
                Map<String, Object> snapshot = new LinkedHashMap<>();
                snapshot.put("id", version.id());
                snapshot.put("version", version.version());
                snapshot.put("channel", version.channel());
                snapshot.put("config", version.config());
                node.put("agentSnapshot", snapshot);
            }
            if ("subflow".equals(node.get("type"))) {
                long templateId = id(node.get("templateId"), "templateId");
                if (!ancestors.add(templateId)) throw new IllegalArgumentException("Recursive subflow reference");
                List<String> configs = jdbc.queryForList("SELECT config::text FROM workflow_template WHERE tenant_id=? AND id=?",
                        String.class, tenantId, templateId);
                if (configs.isEmpty()) throw new NoSuchElementException("Workflow template not found");
                Map<String, Object> child;
                try { child = mapper.readValue(configs.getFirst(), new TypeReference<>() {}); }
                catch (Exception exception) { throw new IllegalArgumentException("Invalid subflow configuration", exception); }
                node.put("subflowSnapshot", capture(tenantId, child, routingKey, ancestors, nodePaths, depth + 1, path + "/"));
                ancestors.remove(templateId);
            }
        }
        frozen.put("nodes", graph.nodes);
        frozen.put("snapshotVersion", 1);
        return frozen;
    }

    private long id(Object value, String field) {
        try {
            long id = Long.parseLong(String.valueOf(value));
            if (id > 0) return id;
        } catch (NumberFormatException ignored) { }
        throw new IllegalArgumentException(field + " must be a positive integer");
    }
}
