package com.agenthub.platform.service;

import com.agenthub.agent.repository.AgentDefinitionRepository;
import com.agenthub.approval.repository.ApprovalRequestRepository;
import com.agenthub.audit.repository.AuditLogRepository;
import com.agenthub.user.repository.UserRepository;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.domain.Pageable;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClient;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import com.agenthub.security.CurrentUser;

@Service
public class PlatformOverviewService {

    private final AgentDefinitionRepository agentRepository;
    private final ApprovalRequestRepository approvalRepository;
    private final AuditLogRepository auditLogRepository;
    private final UserRepository userRepository;
    private final JdbcTemplate jdbcTemplate;
    private final RestClient runtimeClient;
    private final CurrentUser currentUser;
    private final String internalToken;

    public PlatformOverviewService(
            AgentDefinitionRepository agentRepository,
            ApprovalRequestRepository approvalRepository,
            AuditLogRepository auditLogRepository,
            UserRepository userRepository,
            JdbcTemplate jdbcTemplate,
            CurrentUser currentUser,
            @Value("${python.runtime.base-url:http://localhost:8000}") String runtimeBaseUrl,
            @Value("${agenthub.internal-token}") String internalToken) {
        this.agentRepository = agentRepository;
        this.approvalRepository = approvalRepository;
        this.auditLogRepository = auditLogRepository;
        this.userRepository = userRepository;
        this.jdbcTemplate = jdbcTemplate;
        this.currentUser = currentUser;
        this.internalToken = internalToken;
        this.runtimeClient = RestClient.builder().baseUrl(runtimeBaseUrl).build();
    }

    public Map<String, Object> getOverview() {
        Map<String, Object> overview = new LinkedHashMap<>();
        overview.put("agents", agentMetrics());
        overview.put("governance", governanceMetrics());
        overview.put("usage", usageMetrics());
        overview.put("runtime", runtimeSnapshot());
        overview.put("observations", observations(jdbcTemplate, currentUser.tenantId()));
        overview.put("recentActivity", auditLogRepository
                .findByTenantIdOrderByCreatedAtDesc(currentUser.tenantId(), Pageable.ofSize(8))
                .getContent().stream().map(event -> Map.of("id", event.getId(), "eventType", event.getEventType(),
                        "createdAt", event.getCreatedAt(), "result", java.util.Objects.toString(event.getResult(), "unknown"))).toList());
        return overview;
    }

    public static Map<String,Object> observations(JdbcTemplate jdbc, long tenant) {
        var counts = jdbc.queryForMap("""
                SELECT count(*) FILTER (WHERE e.status IN ('failed','partial_failed')
                  AND e.completed_at >= now() - interval '24 hours') AS failed,
                  count(*) FILTER (WHERE e.status='running') AS running,
                  count(*) FILTER (WHERE e.status='waiting_for_approval') AS waiting
                FROM workspace_execution e JOIN workspace_resource r ON r.id=e.resource_id AND r.tenant_id=e.tenant_id
                WHERE e.tenant_id=? AND r.resource_type='workflow'
                """, tenant);
        counts.put("calls", jdbc.queryForList("""
                SELECT s.span_type AS kind, count(*) AS samples,
                       count(*) FILTER (WHERE s.status='failed') AS failed
                FROM execution_span s JOIN execution_trace t ON s.trace_id=t.trace_id
                WHERE t.tenant_id=? AND s.completed_at >= now() - interval '24 hours'
                  AND s.span_type IN ('model','tool') AND s.status IN ('completed','success','failed')
                GROUP BY s.span_type ORDER BY s.span_type
                """, tenant));
        counts.put("recent", jdbc.queryForList("""
                SELECT id, resource_id, name, status FROM (
                  SELECT e.id,e.resource_id,r.name,e.status,
                    row_number() OVER (PARTITION BY e.status ORDER BY e.updated_at DESC,e.id DESC) AS position
                  FROM workspace_execution e JOIN workspace_resource r ON r.id=e.resource_id AND r.tenant_id=e.tenant_id
                  WHERE e.tenant_id=? AND r.resource_type='workflow' AND (e.status IN ('running','waiting_for_approval')
                    OR (e.status IN ('failed','partial_failed') AND e.completed_at>=now()-interval '24 hours'))
                ) recent WHERE position<=3 ORDER BY position,status
                """, tenant));
        return counts;
    }

    private Map<String, Object> agentMetrics() {
        Map<String, Object> metrics = new LinkedHashMap<>();
        metrics.put("total", agentRepository.countByTenantId(currentUser.tenantId()));
        metrics.put("published", agentRepository.countByTenantIdAndStatus(currentUser.tenantId(), "published"));
        metrics.put("draft", agentRepository.countByTenantIdAndStatus(currentUser.tenantId(), "draft"));
        metrics.put("disabled", agentRepository.countByTenantIdAndStatus(currentUser.tenantId(), "disabled"));
        return metrics;
    }

    private Map<String, Object> governanceMetrics() {
        Map<String, Object> metrics = new LinkedHashMap<>();
        metrics.put("pendingApprovals", approvalRepository.countByTenantIdAndStatus(currentUser.tenantId(), "pending"));
        metrics.put("auditEvents", queryLong("SELECT COUNT(*) FROM audit_log WHERE tenant_id = ?"));
        metrics.put("users", userRepository.countByTenantId(currentUser.tenantId()));
        metrics.put("tools", queryLong("SELECT COUNT(*) FROM tool_definition WHERE tenant_id = ?"));
        metrics.put("highRiskTools", queryLong(
                "SELECT COUNT(*) FROM tool_definition WHERE tenant_id = ? AND risk_level = 'high'"));
        return metrics;
    }

    private Map<String, Object> usageMetrics() {
        Map<String, Object> metrics = new LinkedHashMap<>();
        Map<String, Object> monthly = jdbcTemplate.queryForMap(
                "SELECT COALESCE(SUM(input_tokens), 0) AS input_tokens, " +
                "COALESCE(SUM(output_tokens), 0) AS output_tokens " +
                "FROM token_usage WHERE tenant_id = ? AND created_at >= date_trunc('month', NOW())",
                currentUser.tenantId()
        );
        metrics.put("monthlyInputTokens", monthly.get("input_tokens"));
        metrics.put("monthlyOutputTokens", monthly.get("output_tokens"));
        metrics.put("traceEstimate", jdbcTemplate.queryForMap("""
                SELECT sum(total_cost) AS usd, count(total_cost) AS samples FROM execution_trace
                WHERE tenant_id=? AND started_at>=date_trunc('month',now())
                AND usage_source='provider' AND cost_source='estimated_usd'
                """, currentUser.tenantId()));
        metrics.put("last7Days", jdbcTemplate.queryForList(
                "SELECT TO_CHAR(created_at::date, 'MM-DD') AS day, " +
                "SUM(input_tokens + output_tokens) AS tokens, SUM(cost) AS cost " +
                "FROM token_usage WHERE tenant_id = ? AND created_at >= NOW() - INTERVAL '7 days' " +
                "GROUP BY created_at::date ORDER BY created_at::date", currentUser.tenantId()
        ));
        return metrics;
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> runtimeSnapshot() {
        try {
            Map<String, Object> snapshot = runtimeClient.get()
                    .uri("/runtime/capabilities")
                    .header("X-Internal-Token", internalToken)
                    .header("X-Tenant-Id", String.valueOf(currentUser.tenantId()))
                    .retrieve()
                    .body(Map.class);
            return snapshot == null ? Map.of("status", "UNKNOWN") : snapshot;
        } catch (Exception exception) {
            return Map.of(
                    "status", "DOWN",
                    "service", "python-runtime",
                    "message", "Python runtime is not reachable"
            );
        }
    }

    private long queryLong(String sql) {
        Long value = jdbcTemplate.queryForObject(sql, Long.class, currentUser.tenantId());
        return value == null ? 0L : value;
    }
}
