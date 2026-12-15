package com.agenthub.workflow.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.agenthub.grpc.PythonAgentClient;
import com.agenthub.grpc.stub.ExecutionRequest;
import com.agenthub.grpc.stub.ExecutionResponse;
import com.agenthub.observability.service.TraceService;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.concurrent.atomic.AtomicReference;
import java.util.*;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;

@Service
public class WorkflowAutomationService {

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final PythonAgentClient runtime;
    private final String runtimeUrl;
    private final HttpClient http = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(Duration.ofSeconds(5)).build();
    private final String internalToken;
    private final WorkflowFailureInjection failureInjection;
    private final WorkflowDefinitionSnapshot snapshots;
    private final TraceService traces;

    public WorkflowAutomationService(JdbcTemplate jdbc, ObjectMapper mapper, PythonAgentClient runtime,
                                     @Value("${python.runtime.base-url:http://localhost:8000}") String runtimeUrl,
                                     @Value("${agenthub.internal-token}") String internalToken,
                                     WorkflowFailureInjection failureInjection, WorkflowDefinitionSnapshot snapshots, TraceService traces) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.runtime = runtime;
        this.runtimeUrl = runtimeUrl.replaceAll("/+$", "");
        this.internalToken = internalToken;
        this.failureInjection = failureInjection;
        this.snapshots = snapshots;
        this.traces = traces;
    }

    public List<Map<String, Object>> templates(Long tenantId) {
        return jdbc.queryForList(
                "SELECT id,template_key,name,description,config::text AS config,version,created_at,updated_at " +
                        "FROM workflow_template WHERE tenant_id=? ORDER BY updated_at DESC", tenantId).stream()
                .map(this::normalizeTemplate).toList();
    }

    public Map<String, Object> createTemplate(Long tenantId, Long userId, Map<String, Object> body) {
        String key = text(body.get("templateKey"));
        if (key.isBlank()) key = "template-" + UUID.randomUUID();
        String name = required(body, "name");
        Map<String, Object> config = asMap(body.getOrDefault("config", Map.of("nodes", List.of())));
        int version = jdbc.queryForObject(
                "SELECT COALESCE(MAX(version),0)+1 FROM workflow_template WHERE tenant_id=? AND template_key=?",
                Integer.class, tenantId, key);
        Long id = jdbc.queryForObject(
                "INSERT INTO workflow_template(tenant_id,template_key,name,description,config,version,created_by) " +
                        "VALUES (?,?,?,?,?::jsonb,?,?) RETURNING id", Long.class, tenantId, key, name,
                text(body.get("description")), json(config), version, userId);
        return getTemplate(tenantId, id);
    }

    @Transactional
    public Map<String, Object> instantiate(Long tenantId, Long userId, Long templateId, Map<String, Object> body) {
        Map<String, Object> template = getTemplate(tenantId, templateId);
        String name = text(body.get("name"));
        if (name.isBlank()) name = template.get("name") + " Copy";
        Long id = jdbc.queryForObject(
                "INSERT INTO workspace_resource(tenant_id,resource_type,resource_key,name,description,config,status,created_by) " +
                        "VALUES (?,'workflow',?,?,?,?::jsonb,'draft',?) RETURNING id", Long.class, tenantId,
                "workflow-" + UUID.randomUUID(), name, template.get("description"),
                json(template.get("config")), userId);
        return jdbc.queryForMap("SELECT id,resource_key,name,description,config::text AS config,status,created_at,updated_at " +
                "FROM workspace_resource WHERE id=?", id);
    }

    @Transactional
    public Map<String, Object> attachSubflow(Long tenantId, Long workflowId, Long templateId, Map<String, Object> body) {
        Map<String, Object> workflow = requireWorkflow(tenantId, workflowId);
        Map<String, Object> template = getTemplate(tenantId, templateId);
        Map<String, Object> config = parseMap(workflow.get("config"));
        List<Map<String, Object>> nodes = mutableNodes(config.get("nodes"));
        Map<String, Object> node = new LinkedHashMap<>();
        node.put("id", text(body.get("nodeId")).isBlank() ? "subflow-" + UUID.randomUUID() : text(body.get("nodeId")));
        node.put("type", "subflow");
        node.put("title", text(body.get("title")).isBlank() ? template.get("name") : text(body.get("title")));
        node.put("detail", "Reusable workflow template v" + template.get("version"));
        node.put("templateId", templateId);
        node.put("templateVersion", template.get("version"));
        node.put("inputMapping", body.getOrDefault("inputMapping", Map.of()));
        node.put("x", intValue(body.get("x"), 250));
        node.put("y", intValue(body.get("y"), 250));
        nodes.add(node);
        config.put("nodes", nodes);
        jdbc.update("UPDATE workspace_resource SET config=?::jsonb,updated_at=NOW() WHERE id=? AND tenant_id=?",
                json(config), workflowId, tenantId);
        return Map.of("workflowId", workflowId, "subflow", node, "nodeCount", nodes.size());
    }

    public List<Map<String, Object>> triggers(Long tenantId) {
        return jdbc.queryForList(
                "SELECT trigger.id,trigger.workflow_id,resource.name AS workflow_name,trigger.trigger_type," +
                        "trigger.trigger_key,trigger.cron_expression,trigger.interval_seconds,trigger.payload::text AS payload," +
                        "trigger.enabled,trigger.next_run_at,trigger.last_run_at,trigger.created_at,trigger.updated_at " +
                        "FROM workflow_trigger trigger JOIN workspace_resource resource ON resource.id=trigger.workflow_id " +
                        "WHERE trigger.tenant_id=? ORDER BY trigger.updated_at DESC", tenantId).stream()
                .map(this::normalizeTrigger).toList();
    }

    public Map<String, Object> createTrigger(Long tenantId, Long userId, Map<String, Object> body) {
        Long workflowId = longValue(body.get("workflowId"));
        requireWorkflow(tenantId, workflowId);
        String type = required(body, "triggerType");
        if (!Set.of("schedule", "webhook").contains(type)) throw new IllegalArgumentException("Unsupported triggerType");
        String key = text(body.get("triggerKey"));
        if (key.isBlank()) key = type + "-" + UUID.randomUUID();
        String secret = type.equals("webhook") ? UUID.randomUUID() + "." + UUID.randomUUID() : null;
        int interval = intValue(body.get("intervalSeconds"), 3600);
        if (type.equals("schedule") && interval < 30) throw new IllegalArgumentException("intervalSeconds must be at least 30");
        Long id = jdbc.queryForObject(
                "INSERT INTO workflow_trigger(tenant_id,workflow_id,trigger_type,trigger_key,secret_hash,cron_expression," +
                        "interval_seconds,payload,next_run_at,created_by) VALUES (?,?,?,?,?,?,?,?::jsonb,?::timestamp,?) RETURNING id",
                Long.class, tenantId, workflowId, type, key, secret == null ? null : sha256(secret),
                text(body.get("cronExpression")), type.equals("schedule") ? interval : null,
                json(body.getOrDefault("payload", Map.of())),
                type.equals("schedule") ? LocalDateTime.now().plusSeconds(interval).toString() : null, userId);
        Map<String, Object> result = new LinkedHashMap<>(getTrigger(tenantId, id));
        if (secret != null) result.put("secret", secret);
        result.put("secretReturnedOnce", secret != null);
        return result;
    }

    @Transactional
    public Map<String, Object> fireWebhook(String triggerKey, String secret, Map<String, Object> payload) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT * FROM workflow_trigger WHERE trigger_key=? AND trigger_type='webhook' AND enabled=TRUE",
                triggerKey);
        if (rows.isEmpty()) throw new NoSuchElementException("Webhook trigger not found");
        Map<String, Object> trigger = rows.get(0);
        if (!MessageDigest.isEqual(sha256(secret).getBytes(StandardCharsets.UTF_8),
                text(trigger.get("secret_hash")).getBytes(StandardCharsets.UTF_8))) {
            throw new SecurityException("Invalid webhook trigger secret");
        }
        Map<String, Object> merged = new LinkedHashMap<>(parseMap(trigger.get("payload")));
        if (payload != null) merged.putAll(payload);
        return enqueue(trigger, merged, "webhook");
    }

    @Scheduled(fixedDelayString = "${agenthub.workflow.scheduler-interval-ms:15000}", initialDelay = 15000)
    @Transactional
    public void enqueueDueSchedules() {
        List<Map<String, Object>> due = jdbc.queryForList(
                "SELECT * FROM workflow_trigger WHERE trigger_type='schedule' AND enabled=TRUE " +
                        "AND next_run_at<=NOW() FOR UPDATE SKIP LOCKED");
        for (Map<String, Object> trigger : due) {
            enqueue(trigger, parseMap(trigger.get("payload")), "schedule");
            int interval = ((Number) trigger.get("interval_seconds")).intValue();
            jdbc.update("UPDATE workflow_trigger SET last_run_at=NOW(),next_run_at=NOW()+(?*INTERVAL '1 second')," +
                    "updated_at=NOW() WHERE id=?", interval, trigger.get("id"));
        }
    }

    @Transactional
    public Map<String, Object> enqueueManual(Long tenantId, Long userId, Long workflowId,
                                              Map<String, Object> input, String idempotencyKey) {
        Map<String, Object> workflow = requireWorkflow(tenantId, workflowId);
        Map<String, Object> definition = parseMap(workflow.get("config"));
        new WorkflowGraph(definition);
        if (idempotencyKey != null && !idempotencyKey.isBlank()) {
            List<Map<String, Object>> existing = jdbc.queryForList(
                    "SELECT id,status,result::text AS result,started_at FROM workspace_execution " +
                            "WHERE tenant_id=? AND resource_id=? AND idempotency_key=?",
                    tenantId, workflowId, idempotencyKey);
            if (!existing.isEmpty()) return normalizeExecution(existing.getFirst());
        }
        definition = snapshots.capture(tenantId, definition, UUID.randomUUID().toString());
        List<Long> inserted = jdbc.queryForList(
                "INSERT INTO workspace_execution(resource_id,tenant_id,execution_type,status,result,input,current_step," +
                        "idempotency_key,created_by,definition_snapshot) VALUES (?,?,'workflow_run','queued',?::jsonb,?::jsonb,0,?,?,?::jsonb) " +
                        "ON CONFLICT (tenant_id,resource_id,idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING RETURNING id",
                Long.class, workflowId, tenantId,
                json(Map.of("workflowId", workflowId, "workflowName", workflow.get("name"), "steps", List.of(), "status", "queued")),
                json(input), idempotencyKey == null || idempotencyKey.isBlank() ? null : idempotencyKey, userId, json(definition));
        if (inserted.isEmpty()) {
            return normalizeExecution(jdbc.queryForMap(
                    "SELECT id,status,result::text AS result,started_at FROM workspace_execution " +
                            "WHERE tenant_id=? AND resource_id=? AND idempotency_key=?",
                    tenantId, workflowId, idempotencyKey));
        }
        Long executionId = inserted.getFirst();
        persistDependencies(executionId, definition, "");
        jdbc.update("INSERT INTO workflow_execution_event(execution_id,event_type,payload) VALUES (?,'queued',?::jsonb)",
                executionId, json(Map.of("source", "manual")));
        return Map.of("executionId", executionId, "workflowId", workflowId, "status", "queued");
    }

    @Scheduled(fixedDelayString = "${agenthub.workflow.worker-interval-ms:2000}", initialDelay = 3000)
    public void processQueuedExecutions() {
        String workerId = UUID.randomUUID().toString();
        jdbc.update("UPDATE workspace_execution SET status='failed',worker_id=NULL,lease_expires_at=NULL," +
                "completed_at=NOW(),last_error='Worker lease expired. Review side effects before manual retry.',updated_at=NOW() " +
                "WHERE status='running' AND lease_expires_at<NOW()");
        List<Long> claimed = jdbc.queryForList("""
                WITH candidates AS (
                    SELECT id FROM workspace_execution
                    WHERE status IN ('queued','retrying') AND next_attempt_at<=NOW()
                    ORDER BY started_at FOR UPDATE SKIP LOCKED LIMIT 1
                )
                UPDATE workspace_execution execution
                SET status='running',worker_id=?,lease_expires_at=NOW()+INTERVAL '10 minutes',
                    attempt_count=attempt_count+1,updated_at=NOW()
                FROM candidates WHERE execution.id=candidates.id RETURNING execution.id
                """, Long.class, workerId);
        for (Long executionId : claimed) {
            try (var heartbeat = java.util.concurrent.Executors.newSingleThreadScheduledExecutor()) {
                heartbeat.scheduleWithFixedDelay(() -> jdbc.update("UPDATE workspace_execution SET lease_expires_at=now()+interval '10 minutes' " +
                        "WHERE id=? AND worker_id=? AND status='running' AND lease_expires_at>now()", executionId, workerId),
                        60, 60, java.util.concurrent.TimeUnit.SECONDS);
                executeWorkflow(executionId, workerId);
            } catch (Exception exception) {
                failOrRetry(executionId, workerId, exception);
            }
        }
    }

    private void executeWorkflow(Long executionId, String workerId) {
        Map<String, Object> execution = jdbc.queryForMap("""
                SELECT execution.id,execution.tenant_id,execution.created_by,execution.current_step,execution.worker_id,
                       execution.input::text AS input,execution.result::text AS result,execution.attempt_count,
                       resource.id AS workflow_id,resource.name AS workflow_name,
                       COALESCE(execution.definition_snapshot,resource.config)::text AS config
                FROM workspace_execution execution JOIN workspace_resource resource ON resource.id=execution.resource_id
                WHERE execution.id=? AND execution.worker_id=?
                """, executionId, workerId);
        long tenantId = ((Number) execution.get("tenant_id")).longValue();
        Map<String, Object> input = parseMap(execution.get("input"));
        Map<String, Object> result = parseMap(execution.get("result"));
        List<Map<String, Object>> steps = mutableNodes(result.get("steps"));
        WorkflowGraph graph = new WorkflowGraph(parseMap(execution.get("config")));
        List<Map<String, Object>> nodes = graph.nodes;
        Map<String, Map<String, Object>> outputs = new LinkedHashMap<>();
        for (Map<String, Object> prior : steps) {
            if ("completed".equals(prior.get("status"))) outputs.put(text(prior.get("nodeId")), outputMap(prior.get("output")));
        }
        boolean failedRun = false;
        Set<String> settled = new HashSet<>();
        boolean resumingApproval = steps.stream().anyMatch(prior -> "waiting_for_approval".equals(prior.get("status")));
        if (resumingApproval) {
            for (Map<String, Object> prior : steps) {
                if ("failed".equals(prior.get("status"))) {
                    settled.add(text(prior.get("nodeId")));
                    failedRun = true;
                }
            }
        }
        var permits = new java.util.concurrent.Semaphore(8, true);
        try (var pool = java.util.concurrent.Executors.newFixedThreadPool(Math.min(8, nodes.size()))) {
        while (settled.size() < nodes.size()) {
            if (jdbc.update("UPDATE workspace_execution SET lease_expires_at=NOW()+INTERVAL '10 minutes' " +
                    "WHERE id=? AND worker_id=? AND status='running' AND lease_expires_at>now()", executionId, workerId) == 0) return;
            List<Integer> ready = new ArrayList<>();
            for (int i = 0; i < nodes.size(); i++) {
                String id = text(nodes.get(i).get("id"));
                if (!settled.contains(id) && settled.containsAll(graph.dependencies(id))) ready.add(i);
            }
            if (ready.isEmpty()) throw new IllegalStateException("Workflow scheduler cannot advance");
            List<java.util.concurrent.Future<NodeResult>> futures = new ArrayList<>();
            boolean waitingApproval = false;
            for (int index : ready) {
            Map<String, Object> node = nodes.get(index);
            String nodeId = text(node.getOrDefault("id", index + 1));
            String type = text(node.getOrDefault("type", "unknown"));
            if (outputs.containsKey(nodeId)) { settled.add(nodeId); continue; }
            List<Map<String, Object>> saved = jdbc.queryForList(
                    "SELECT artifact::text AS artifact FROM workflow_node_run WHERE execution_id=? AND node_id=? " +
                            "AND status='completed' AND artifact IS NOT NULL ORDER BY attempt DESC LIMIT 1",
                    executionId, nodeId);
            if (!saved.isEmpty()) {
                Map<String, Object> artifact = parseMap(saved.getFirst().get("artifact"));
                outputs.put(nodeId, artifact);
                replaceStep(steps, index, step(node, index, "completed", artifact));
                Integer completionEvents = jdbc.queryForObject(
                        "SELECT COUNT(*) FROM workflow_execution_event WHERE execution_id=? AND node_id=? AND event_type='node_completed'",
                        Integer.class, executionId, nodeId);
                if (completionEvents != null && completionEvents == 0)
                    event(executionId, nodeId, "node_completed", Map.of("recovered", true));
                persistResult(executionId, workerId, index + 1, "running", execution, steps, null);
                settled.add(nodeId);
                continue;
            }
            if (!graph.active(nodeId, outputs)) {
                Map<String, Object> skipped = step(node, index, "skipped", Map.of());
                replaceStep(steps, index, skipped);
                recordNode(executionId, node, execution, "skipped", null);
                persistResult(executionId, workerId, index + 1, "running", execution, steps, null);
                settled.add(nodeId);
                continue;
            }
            if ("approval".equals(type) && !approved(executionId, nodeId)) {
                Map<String, Object> waiting = step(node, index, "waiting_for_approval", Map.of());
                replaceStep(steps, index, waiting);
                recordNode(executionId, node, execution, "waiting_for_approval", null);
                event(executionId, nodeId, "waiting_for_approval", waiting);
                waitingApproval = true;
                continue;
            }
            Map<String, Map<String, Object>> available = new LinkedHashMap<>(outputs);
            int order = index;
            futures.add(pool.submit(() -> runNode(executionId, tenantId, execution, input, graph, node, order, available, "", 0, permits)));
            }
            for (var future : futures) {
                NodeResult nodeResult;
                try { nodeResult = future.get(); }
                catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); throw new IllegalStateException("Workflow interrupted", interrupted); }
                catch (java.util.concurrent.ExecutionException failure) { throw new IllegalStateException("Node worker failed", failure.getCause()); }
                replaceStep(steps, nodeResult.index(), nodeResult.step());
                settled.add(nodeResult.nodeId());
                if (nodeResult.failed()) failedRun = true;
                else outputs.put(nodeResult.nodeId(), outputMap(nodeResult.output()));
                persistResult(executionId, workerId, settled.size(), "running", execution, steps, null);
            }
            if (waitingApproval) {
                persistResult(executionId, workerId, settled.size(), "waiting_for_approval", execution, steps, null);
                return;
            }
        }
        }
        String finalStatus = failedRun ? "failed" : "completed";
        persistResult(executionId, workerId, nodes.size(), finalStatus, execution, steps,
                failedRun ? "One or more nodes failed. See node diagnostics." : null);
        event(executionId, "", finalStatus, Map.of("stepCount", nodes.size()));
    }

    private record NodeResult(int index, String nodeId, Map<String, Object> step, Object output, boolean failed) {}

    private NodeResult runNode(Long executionId, long tenantId, Map<String, Object> execution,
                               Map<String, Object> input, WorkflowGraph graph, Map<String, Object> node,
                               int index, Map<String, Map<String, Object>> outputs, String parent, int depth,
                               java.util.concurrent.Semaphore permits) {
            Map<String, Object> local = node;
            if (!parent.isEmpty()) node = scopedNode(local, parent);
            String nodeId = text(node.get("id"));
            String type = text(node.getOrDefault("type", "unknown"));
            int firstAttempt = jdbc.queryForObject("SELECT COALESCE(MAX(attempt),0)+1 FROM workflow_node_run WHERE execution_id=? AND node_id=?", Integer.class, executionId, nodeId);
            for (int retry = 0; retry < 3; retry++) {
            Map<String, Object> attemptExecution = new LinkedHashMap<>(execution);
            attemptExecution.put("attempt_count", firstAttempt + retry);
            event(executionId, nodeId, "node_started", parent.isEmpty() ? Map.of("type", type, "order", index + 1)
                    : Map.of("type", type, "order", index + 1, "parentNodeId", parent));
            Object output;
            try {
                recordNode(executionId, node, attemptExecution, "running", null);
                // Coordinators must not hold a permit while waiting for their descendants.
                boolean leaf = !"subflow".equals(type);
                if (leaf) permits.acquire();
                try {
                    failureInjection.check(nodeId);
                    Map<String, Object> nodeInput = graph.input(local, input, outputs);
                    output = executeNode(executionId, tenantId, attemptExecution, nodeInput, node, depth, permits);
                } finally {
                    if (leaf) permits.release();
                }
                completeNode(executionId, node, attemptExecution, output);
            } catch (Exception exception) {
                String errorType = errorType(exception, type);
                Map<String, Object> failed = step(node, index, "failed", Map.of());
                failed.put("executionId", executionId);
                failed.put("agentId", node.get("agentId"));
                failed.put("errorType", errorType);
                failed.put("timestamp", java.time.Instant.now().toString());
                failed.put("attempt", attemptExecution.get("attempt_count"));
                failed.put("upstreamInputSource", node.getOrDefault("inputRefs", List.of()));
                recordNode(executionId, node, attemptExecution, "failed", errorType);
                event(executionId, nodeId, "execution_error", failed);
                if (retry < 2 && "TIMEOUT".equals(errorType) && retrySafe(node)) {
                    event(executionId, nodeId, "node_retry_scheduled", Map.of("attempt", firstAttempt + retry + 1));
                    try { Thread.sleep(200L << retry); }
                    catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); return new NodeResult(index, nodeId, failed, null, true); }
                    continue;
                }
                return new NodeResult(index, nodeId, failed, null, true);
            }
            Map<String, Object> completed = step(node, index, "completed", output);
            event(executionId, nodeId, "node_completed", completed);
            return new NodeResult(index, nodeId, completed, output, false);
            }
            throw new IllegalStateException("Node retry loop exhausted");
    }

    private Object executeNode(Long executionId, long tenantId, Map<String, Object> execution,
                               Map<String, Object> input, Map<String, Object> node, int depth, java.util.concurrent.Semaphore permits) {
        if (depth > 5) throw new IllegalStateException("Subflow nesting exceeds five levels");
        String type = text(node.getOrDefault("type", "unknown"));
        return switch (type) {
            case "entry", "output" -> input;
            case "branch" -> {
                Map<String, Object> condition = asMap(node.get("condition"));
                String field = text(condition.get("field"));
                if (!input.containsKey(field)) throw new WorkflowGraph.DependencyMissingException("Missing branch field " + field);
                yield Map.of("branch", Objects.equals(input.get(field), condition.get("equals")), "result", input);
            }
            case "agent" -> executeAgent(executionId, tenantId, execution, input, node);
            case "tool" -> executeTool(tenantId, input, node, reserveDispatch(executionId, execution, node));
            case "subflow" -> executeSubflow(executionId, tenantId, execution, input, node, depth + 1, permits);
            case "approval" -> Map.of("approved", true);
            default -> throw new IllegalArgumentException("Unsupported workflow node type: " + type);
        };
    }

    private boolean retrySafe(Map<String, Object> node) {
        return "NONE".equals(node.get("sideEffect")) ||
                ("tool".equals(node.get("type")) && "IDEMPOTENT".equals(node.get("sideEffect")));
    }

    private String reserveDispatch(Long executionId, Map<String, Object> execution, Map<String, Object> node) {
        UUID id = UUID.nameUUIDFromBytes((executionId + ":" + node.get("id")).getBytes(java.nio.charset.StandardCharsets.UTF_8));
        if (retrySafe(node)) return id.toString();
        int reserved = jdbc.update("""
                UPDATE workflow_node_run SET dispatch_id=? WHERE execution_id=? AND node_id=? AND attempt=?
                AND dispatch_id IS NULL AND status='running' AND EXISTS (
                  SELECT 1 FROM workspace_execution WHERE id=? AND worker_id=? AND status='running'
                    AND lease_expires_at>now() FOR UPDATE)
                """, id, executionId, text(node.get("id")), intValue(execution.get("attempt_count"), 1),
                executionId, execution.get("worker_id"));
        if (reserved != 1) throw new IllegalStateException("Dispatch requires reconciliation or an active lease");
        return id.toString();
    }

    private String executeAgent(Long executionId, long tenantId, Map<String, Object> execution,
                                Map<String, Object> input, Map<String, Object> node) {
        long agentId = number(node.get("agentId"), -1);
        if (agentId < 1) throw new IllegalArgumentException("Agent node requires agentId");
        Integer agents = jdbc.queryForObject("SELECT COUNT(*) FROM agent_definition WHERE id=? AND tenant_id=? AND status='published'",
                Integer.class, agentId, tenantId);
        if (agents == null || agents == 0) throw new IllegalArgumentException("Published Agent not found in current tenant");
        String message = text(input.get("message"));
        if (message.isBlank()) message = json(input);
        if (!text(node.get("prompt")).isBlank()) message = text(node.get("prompt")) + "\n\n" + message;
        StringBuilder reply = new StringBuilder();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        AtomicReference<String> runtimeError = new AtomicReference<>();
        Map<String, Object> snapshot = asMap(node.get("agentSnapshot"));
        if (snapshot.isEmpty()) throw new WorkflowGraph.DependencyMissingException("Agent snapshot is missing. Create a new execution.");
        Map<String, Object> agentConfig = asMap(snapshot.get("config"));
        String sessionId = "workflow-" + executionId + "-" + sha256(text(node.get("id"))).substring(0, 20) + "-" + execution.get("attempt_count");
        UUID traceId = traces.start(tenantId, sessionId, agentId, longValue(snapshot.get("id")),
                text(agentConfig.get("model")), "workflow_snapshot", null);
        traces.capture(traceId, tenantId, longValue(execution.get("created_by")), message);
        jdbc.update("UPDATE workflow_node_run SET trace_id=?,agent_version_id=?,agent_version=?,model=? WHERE execution_id=? AND node_id=? AND attempt=?",
                traceId, longValue(snapshot.get("id")), intValue(snapshot.get("version"), 0), text(agentConfig.get("model")),
                executionId, text(node.get("id")), intValue(execution.get("attempt_count"), 1));
        java.time.Instant started = java.time.Instant.now();
        java.util.concurrent.atomic.AtomicLong firstToken = new java.util.concurrent.atomic.AtomicLong(-1);
        Map<String, java.time.Instant> toolStarts = new java.util.concurrent.ConcurrentHashMap<>();
        ExecutionRequest request = ExecutionRequest.newBuilder()
                .setSessionId(sessionId)
                .setAgentId(String.valueOf(agentId)).setTenantId(String.valueOf(tenantId))
                .putVariables("agent_snapshot", json(snapshot.get("config")))
                .putVariables("agent_version", text(snapshot.get("version")))
                .putVariables("trace_id", traceId.toString())
                .putVariables("dispatch_id", reserveDispatch(executionId, execution, node))
                .setUserId(text(execution.get("created_by"))).setMessage(message).setChannel("workflow").build();
        Map<String, String> telemetry = new java.util.concurrent.ConcurrentHashMap<>();
        try {
            runtime.executeAgent(request, response -> {
                if (response.getType() == ExecutionResponse.Type.COMPLETE || response.getType() == ExecutionResponse.Type.ERROR)
                    telemetry.putAll(response.getMetadataMap());
                if (response.getType() == ExecutionResponse.Type.TEXT) {
                    reply.append(response.getContent());
                    firstToken.compareAndSet(-1, traces.elapsedMillis(started));
                }
                if (response.getType() == ExecutionResponse.Type.ERROR) runtimeError.set(response.getContent());
                if (response.getType() == ExecutionResponse.Type.TOOL_START) toolStarts.put(response.getToolName(), java.time.Instant.now());
                if (response.getType() == ExecutionResponse.Type.TOOL_END) {
                    var toolStarted = toolStarts.remove(response.getToolName());
                    traces.addSpan(traceId, "tool", response.getToolName(), response.getContent().startsWith("Error:") ? "failed" : "completed",
                            Map.of(), Map.of(), Map.of(), toolStarted == null ? 0 : traces.elapsedMillis(toolStarted));
                }
                if (response.getType() == ExecutionResponse.Type.APPROVAL_WAIT)
                    traces.addSpan(traceId, "approval", response.getToolName(), "waiting", Map.of(), Map.of(), Map.of(), 0);
            }, failure::set, () -> { });
            if (failure.get() != null) throw new IllegalStateException("Agent execution failed", failure.get());
            if (runtimeError.get() != null) throw new IllegalStateException("Agent runtime returned an error");
            traces.finish(traceId, "success", telemetry, traces.elapsedMillis(started), reply.toString());
            return reply.toString();
        } catch (RuntimeException exception) {
            traces.finish(traceId, "failed", telemetry, traces.elapsedMillis(started), null);
            throw exception;
        } finally {
            if (firstToken.get() >= 0) jdbc.update("UPDATE execution_trace SET first_token_latency_ms=? WHERE trace_id=?", firstToken.get(), traceId);
        }
    }

    private Object executeTool(long tenantId, Map<String, Object> input, Map<String, Object> node, String dispatchId) {
        String toolName = text(node.get("toolName"));
        if (toolName.isBlank()) toolName = text(node.get("toolCode"));
        if (toolName.isBlank()) toolName = text(node.get("detail"));
        if (toolName.isBlank()) throw new IllegalArgumentException("Tool node requires toolName");
        Map<String, Object> arguments = new LinkedHashMap<>(asMap(node.get("arguments")));
        if (arguments.isEmpty()) {
            if (input.get("arguments") instanceof Map<?, ?>) arguments.putAll(asMap(input.get("arguments")));
            else arguments.putAll(input);
        }
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(runtimeUrl + "/internal/tools/execute"))
                    .header("Idempotency-Key", dispatchId)
                    .header("X-Tool-Side-Effect", text(node.getOrDefault("sideEffect", "NON_IDEMPOTENT")))
                    .timeout(Duration.ofSeconds(30)).header("Content-Type", "application/json")
                    .header("X-Internal-Token", internalToken).header("X-Tenant-Id", String.valueOf(tenantId))
                    .POST(HttpRequest.BodyPublishers.ofString(json(Map.of("toolName", toolName, "arguments", arguments))))
                    .build();
            HttpResponse<String> raw = http.send(request, HttpResponse.BodyHandlers.ofString());
            if (raw.statusCode() == 504) throw new java.net.http.HttpTimeoutException("Tool runtime timed out");
            if (raw.statusCode() == 409) throw new SecurityException("Tool policy or dispatch conflict");
            if (raw.statusCode() != 200) throw new IllegalStateException("Tool runtime returned HTTP " + raw.statusCode());
            Map<String, Object> response = parseMap(raw.body());
            if (!"ok".equals(response.get("status"))) throw new IllegalStateException("Tool execution failed");
            return response.get("result");
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Tool execution interrupted", exception);
        } catch (Exception exception) {
            throw new IllegalStateException("Tool execution request failed", exception);
        }
    }

    private Map<String, Object> scopedNode(Map<String, Object> child, String parent) {
        Map<String, Object> tracked = new LinkedHashMap<>(child);
        tracked.put("id", parent + "/" + child.get("id"));
        tracked.put("inputRefs", WorkflowGraph.maps(child.get("inputRefs")).stream().map(ref ->
                Map.of("fromNodeId", parent + "/" + ref.get("fromNodeId"), "outputKey", ref.get("outputKey"))).toList());
        return tracked;
    }

    private Object executeSubflow(Long executionId, long tenantId, Map<String, Object> execution,
                                  Map<String, Object> input, Map<String, Object> node, int depth, java.util.concurrent.Semaphore permits) {
        long templateId = number(node.get("templateId"), -1);
        if (templateId < 1) throw new IllegalArgumentException("Subflow node requires templateId");
        Map<String, Object> definition = asMap(node.get("subflowSnapshot"));
        if (definition.isEmpty()) throw new WorkflowGraph.DependencyMissingException("Subflow snapshot is missing. Create a new execution.");
        WorkflowGraph graph = new WorkflowGraph(definition);
        Map<String, Map<String, Object>> outputs = new LinkedHashMap<>();
        String parent = text(node.get("id"));
        Set<String> settled = new HashSet<>();
        boolean failed = false;
        if (graph.nodes.stream().anyMatch(child -> "approval".equals(child.get("type"))))
            throw new IllegalStateException("Approval nodes must be promoted to the parent workflow");
        try (var pool = java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor()) {
            while (settled.size() < graph.nodes.size()) {
                var ready = graph.nodes.stream().filter(child -> !settled.contains(text(child.get("id")))
                        && settled.containsAll(graph.dependencies(text(child.get("id"))))).limit(8).toList();
                if (ready.isEmpty()) throw new IllegalStateException("Subflow cannot advance");
                var available = Map.copyOf(outputs);
                var batch = new LinkedHashMap<String, java.util.concurrent.CompletableFuture<NodeResult>>();
                for (var child : ready) {
                    String id = text(child.get("id"));
                    var tracked = scopedNode(child, parent);
                    var saved = jdbc.queryForList("SELECT artifact::text AS artifact FROM workflow_node_run WHERE execution_id=? AND node_id=? " +
                            "AND status='completed' AND artifact IS NOT NULL ORDER BY attempt DESC LIMIT 1", executionId, tracked.get("id"));
                    if (!saved.isEmpty()) outputs.put(id, parseMap(saved.getFirst().get("artifact")));
                    else if (!graph.active(id, available)) recordNode(executionId, tracked, execution, "skipped", null);
                    else batch.put(id, java.util.concurrent.CompletableFuture.supplyAsync(() -> runNode(executionId, tenantId,
                            execution, input, graph, child, graph.nodes.indexOf(child), available, parent, depth, permits), pool));
                    settled.add(id);
                }
                for (var item : batch.entrySet()) {
                    NodeResult result = item.getValue().join();
                    if (result.failed()) failed = true;
                    else outputs.put(item.getKey(), outputMap(result.output()));
                }
            }
        }
        if (failed) throw new IllegalStateException("Subflow node failed");
        return Map.of("result", outputs);
    }

    private void persistResult(Long executionId, String workerId, int currentStep, String status,
                               Map<String, Object> execution, List<Map<String, Object>> steps, String error) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("workflowId", execution.get("workflow_id"));
        result.put("workflowName", execution.get("workflow_name"));
        result.put("steps", steps);
        result.put("status", status);
        jdbc.update("UPDATE workspace_execution SET status=?,result=?::jsonb,current_step=?,last_error=?," +
                        "worker_id=CASE WHEN ? IN ('running') THEN worker_id ELSE NULL END," +
                        "lease_expires_at=CASE WHEN ? IN ('running') THEN lease_expires_at ELSE NULL END," +
                        "completed_at=CASE WHEN ? IN ('completed','failed','cancelled') THEN NOW() ELSE completed_at END,updated_at=NOW() " +
                        "WHERE id=? AND worker_id=?",
                status, json(result), currentStep, error, status, status, status, executionId, workerId);
    }

    private void failOrRetry(Long executionId, String workerId, Exception exception) {
        String error = "Workflow infrastructure failure: " + exception.getClass().getSimpleName();
        jdbc.update("UPDATE workspace_execution SET status='failed',last_error=?," +
                        "worker_id=NULL,lease_expires_at=NULL,completed_at=NOW()," +
                        "updated_at=NOW() WHERE id=? AND worker_id=?",
                error, executionId, workerId);
        event(executionId, "", "execution_error", Map.of("errorType", "UNKNOWN", "timestamp", java.time.Instant.now().toString(),
                "missingFields", List.of("nodeId", "agentId")));
    }

    private Map<String, Object> outputMap(Object output) {
        if (output instanceof Map<?, ?>) return asMap(output);
        Map<String, Object> wrapped = new LinkedHashMap<>();
        wrapped.put("result", output);
        return wrapped;
    }

    static String errorType(Throwable exception, String nodeType) {
        for (Throwable cause = exception; cause != null; cause = cause.getCause()) {
            if (cause instanceof java.util.concurrent.TimeoutException || cause instanceof java.net.http.HttpTimeoutException)
                return "TIMEOUT";
            if (cause instanceof WorkflowGraph.DependencyMissingException) return "DEPENDENCY_MISSING";
            if (cause instanceof IllegalArgumentException) return "VALIDATION_ERROR";
            if (cause instanceof SecurityException) return "POLICY_REJECTED";
        }
        return "tool".equals(nodeType) ? "TOOL_ERROR" : "UNKNOWN";
    }

    private void recordNode(Long executionId, Map<String, Object> node, Map<String, Object> execution,
                            String status, String errorType) {
        Map<String, Object> snapshot = asMap(node.get("agentSnapshot"));
        jdbc.update("INSERT INTO workflow_node_run(execution_id,node_id,agent_id,status,error_type,attempt,upstream_input_source,agent_version_id,agent_version,model,side_effect) " +
                        "VALUES (?,?,?,?,?,?,?::jsonb,?,?,?,?) ON CONFLICT(execution_id,node_id,attempt) DO UPDATE " +
                        "SET status=EXCLUDED.status,error_type=EXCLUDED.error_type,recorded_at=NOW() WHERE workflow_node_run.status<>'completed' AND workflow_node_run.reconciliation IS NULL",
                executionId, text(node.get("id")), longValue(node.get("agentId")), status, errorType,
                intValue(execution.get("attempt_count"), 1), json(node.getOrDefault("inputRefs", List.of())),
                longValue(snapshot.get("id")), snapshot.get("version"), asMap(snapshot.get("config")).get("model"), node.getOrDefault("sideEffect", "NON_IDEMPOTENT"));
    }

    private void completeNode(Long executionId, Map<String, Object> node, Map<String, Object> execution, Object output) {
        int updated = jdbc.update("UPDATE workflow_node_run SET status='completed',error_type=NULL,artifact=?::jsonb,recorded_at=NOW() " +
                        "WHERE execution_id=? AND node_id=? AND attempt=? AND status='running' AND reconciliation IS NULL " +
                        "AND EXISTS (SELECT 1 FROM workspace_execution WHERE id=? AND worker_id=? AND status='running' AND lease_expires_at>now() FOR UPDATE)",
                json(outputMap(output)), executionId, text(node.get("id")), intValue(execution.get("attempt_count"), 1), executionId, execution.get("worker_id"));
        if (updated != 1) throw new IllegalStateException("Node completion could not be persisted");
    }

    private boolean approved(Long executionId, String nodeId) {
        Integer count = jdbc.queryForObject("SELECT COUNT(*) FROM workflow_execution_event WHERE execution_id=? AND node_id=? AND event_type='approve'",
                Integer.class, executionId, nodeId);
        return count != null && count > 0;
    }

    private void event(Long executionId, String nodeId, String type, Object payload) {
        jdbc.update("INSERT INTO workflow_execution_event(execution_id,node_id,event_type,payload) VALUES (?,?,?,?::jsonb)",
                executionId, nodeId.isBlank() ? null : nodeId, type, json(payload));
    }

    private Map<String, Object> step(Map<String, Object> node, int index, String status, Object output) {
        Map<String, Object> step = new LinkedHashMap<>();
        step.put("order", index + 1);
        step.put("nodeId", node.getOrDefault("id", index + 1));
        step.put("type", text(node.get("type")));
        step.put("title", text(node.getOrDefault("title", "Untitled node")));
        step.put("status", status);
        step.put("output", output == null ? Map.of() : output);
        return step;
    }

    private void replaceStep(List<Map<String, Object>> steps, int index, Map<String, Object> step) {
        while (steps.size() <= index) steps.add(new LinkedHashMap<>());
        steps.set(index, step);
    }

    private Map<String, Object> normalizeExecution(Map<String, Object> row) {
        Map<String, Object> result = new LinkedHashMap<>(row);
        result.put("result", parseMap(row.get("result")));
        result.put("executionId", row.get("id"));
        return result;
    }

    private long number(Object value, long fallback) {
        if (value instanceof Number number) return number.longValue();
        try { return Long.parseLong(String.valueOf(value)); } catch (Exception ignored) { return fallback; }
    }

    private String safe(Throwable throwable) {
        String message = throwable.getMessage();
        if (message == null || message.isBlank()) message = throwable.getClass().getSimpleName();
        return message.length() <= 1000 ? message : message.substring(0, 1000);
    }

    private Map<String, Object> enqueue(Map<String, Object> trigger, Map<String, Object> payload, String source) {
        Long workflowId = ((Number) trigger.get("workflow_id")).longValue();
        Long tenantId = ((Number) trigger.get("tenant_id")).longValue();
        Map<String, Object> definition = parseMap(requireWorkflow(tenantId, workflowId).get("config"));
        new WorkflowGraph(definition);
        definition = snapshots.capture(tenantId, definition, UUID.randomUUID().toString());
        Long executionId = jdbc.queryForObject(
                "INSERT INTO workspace_execution(resource_id,tenant_id,execution_type,status,result,input,current_step," +
                        "idempotency_key,created_by,definition_snapshot) VALUES (?,?,'workflow_run','queued','{}'::jsonb,?::jsonb,0,?,NULL,?::jsonb) RETURNING id",
                Long.class, workflowId, tenantId, json(payload), source + ":" + trigger.get("id") + ":" + UUID.randomUUID(), json(definition));
        persistDependencies(executionId, definition, "");
        Map<String, Object> event = Map.of("source", source, "triggerId", trigger.get("id"));
        jdbc.update("INSERT INTO workflow_execution_event(execution_id,event_type,payload) VALUES (?,'trigger_received',?::jsonb)",
                executionId, json(event));
        jdbc.update("UPDATE workflow_trigger SET last_run_at=NOW(),updated_at=NOW() WHERE id=?", trigger.get("id"));
        return Map.of("executionId", executionId, "workflowId", workflowId, "status", "queued", "source", source);
    }

    private void persistDependencies(Long executionId, Map<String, Object> definition, String prefix) {
        WorkflowGraph graph = new WorkflowGraph(definition);
        for (WorkflowGraph.Edge edge : graph.edges)
            jdbc.update("INSERT INTO workflow_node_dependency(execution_id,from_node,to_node,dependency_type,input_ref) VALUES (?,?,?,'control',?::jsonb)",
                    executionId, prefix + edge.source(), prefix + edge.target(), json(Map.of("condition", edge.condition())));
        for (Map<String, Object> node : graph.nodes) {
            String target = prefix + text(node.get("id"));
            for (Map<String, Object> ref : WorkflowGraph.maps(node.get("inputRefs")))
                jdbc.update("INSERT INTO workflow_node_dependency(execution_id,from_node,to_node,dependency_type,input_ref) VALUES (?,?,?,'input',?::jsonb)",
                        executionId, prefix + text(ref.get("fromNodeId")), target, json(ref));
            if (node.get("subflowSnapshot") instanceof Map<?, ?>)
                persistDependencies(executionId, asMap(node.get("subflowSnapshot")), target + "/");
        }
    }

    private Map<String, Object> getTemplate(Long tenantId, Long templateId) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT id,template_key,name,description,config::text AS config,version,created_at,updated_at " +
                        "FROM workflow_template WHERE tenant_id=? AND id=?", tenantId, templateId);
        if (rows.isEmpty()) throw new NoSuchElementException("Workflow template not found");
        return normalizeTemplate(rows.get(0));
    }

    private Map<String, Object> normalizeTemplate(Map<String, Object> row) {
        Map<String, Object> result = new LinkedHashMap<>(row);
        result.put("config", parseMap(row.get("config")));
        return result;
    }

    private Map<String, Object> getTrigger(Long tenantId, Long triggerId) {
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT id,workflow_id,trigger_type,trigger_key,cron_expression,interval_seconds,payload::text AS payload," +
                        "enabled,next_run_at,last_run_at,created_at,updated_at FROM workflow_trigger WHERE tenant_id=? AND id=?",
                tenantId, triggerId);
        if (rows.isEmpty()) throw new NoSuchElementException("Workflow trigger not found");
        return normalizeTrigger(rows.get(0));
    }

    private Map<String, Object> normalizeTrigger(Map<String, Object> row) {
        Map<String, Object> result = new LinkedHashMap<>(row);
        result.put("payload", parseMap(row.get("payload")));
        return result;
    }

    private Map<String, Object> requireWorkflow(Long tenantId, Long workflowId) {
        if (workflowId == null) throw new IllegalArgumentException("workflowId is required");
        List<Map<String, Object>> rows = jdbc.queryForList(
                "SELECT id,name,description,config::text AS config,status FROM workspace_resource " +
                        "WHERE id=? AND tenant_id=? AND resource_type='workflow'", workflowId, tenantId);
        if (rows.isEmpty()) throw new NoSuchElementException("Workflow not found");
        return rows.get(0);
    }

    private List<Map<String, Object>> mutableNodes(Object value) {
        if (!(value instanceof List<?> list)) return new ArrayList<>();
        List<Map<String, Object>> result = new ArrayList<>();
        for (Object item : list) result.add(new LinkedHashMap<>(asMap(item)));
        return result;
    }

    private String required(Map<String, Object> body, String key) {
        String value = text(body.get(key));
        if (value.isBlank()) throw new IllegalArgumentException(key + " is required");
        return value;
    }
    private String text(Object value) { return value == null ? "" : String.valueOf(value).trim(); }
    private int intValue(Object value, int fallback) {
        if (value instanceof Number number) return number.intValue();
        try { return Integer.parseInt(String.valueOf(value)); } catch (Exception ignored) { return fallback; }
    }
    private Long longValue(Object value) {
        if (value instanceof Number number) return number.longValue();
        try { return Long.valueOf(String.valueOf(value)); } catch (Exception exception) { return null; }
    }
    private Map<String, Object> asMap(Object value) {
        if (value == null) return Map.of();
        return mapper.convertValue(value, new TypeReference<>() {});
    }
    private Map<String, Object> parseMap(Object value) {
        if (value instanceof Map<?, ?>) return asMap(value);
        try { return mapper.readValue(String.valueOf(value), new TypeReference<>() {}); }
        catch (Exception exception) { return new LinkedHashMap<>(); }
    }
    private String json(Object value) {
        try { return mapper.writeValueAsString(value == null ? Map.of() : value); }
        catch (Exception exception) { throw new IllegalArgumentException("Unable to serialize workflow data", exception); }
    }
    private String sha256(String value) {
        if (value == null) value = "";
        try { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                .digest(value.getBytes(StandardCharsets.UTF_8))); }
        catch (Exception exception) { throw new IllegalStateException("SHA-256 is unavailable", exception); }
    }
}
