package com.agenthub.workflow.service;

import com.agenthub.common.response.ApiResponse;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.*;

@RestController
@Profile({"dev", "test"})
@ConditionalOnProperty(name="diagnostics.failure-injection.enabled", havingValue="true")
@RequestMapping("/api/workspace/diagnostic-drill")
public class WorkflowDrillController {
    private final WorkflowFailureInjection injection;
    public WorkflowDrillController(WorkflowFailureInjection injection) { this.injection = injection; }

    @GetMapping
    public ApiResponse<Boolean> available() { return ApiResponse.ok(true); }

    // Isolated probe: no access to the queue, model runtime, tools or business data.
    @PostMapping
    public ApiResponse<Map<String, Object>> run(@RequestParam String nodeId) {
        if (!nodeId.matches("[a-zA-Z0-9_-]{1,100}")) return ApiResponse.error(400, "Invalid node ID");
        try {
            injection.check(nodeId);
            return ApiResponse.error(409, "此节点没有配置演练故障");
        } catch (Exception failure) {
            var run = WorkflowDiagnosticsService.normalize(Map.of("nodeId", nodeId, "status", "failed",
                    "executionId", UUID.randomUUID().toString(), "attempt", 1, "timestamp", java.time.Instant.now().toString(),
                    "errorType", WorkflowAutomationService.errorType(failure, "output")));
            run.put("sandbox", true);
            return ApiResponse.ok(run);
        }
    }
}
