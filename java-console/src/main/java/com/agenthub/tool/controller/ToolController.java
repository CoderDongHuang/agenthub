package com.agenthub.tool.controller;

import com.agenthub.common.response.ApiResponse;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageImpl;
import org.springframework.data.domain.Pageable;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;

import java.util.*;
import com.agenthub.security.CurrentUser;

@RestController
@RequestMapping("/api/tools")
public class ToolController {

    private final JdbcTemplate jdbc;
    private final ObjectMapper objectMapper = new ObjectMapper();
    private final CurrentUser currentUser;

    public ToolController(JdbcTemplate jdbc, CurrentUser currentUser) {
        this.jdbc = jdbc;
        this.currentUser = currentUser;
    }

    private String toJsonString(Object obj) {
        try {
            if (obj instanceof String) return (String) obj;
            return objectMapper.writeValueAsString(obj);
        } catch (Exception e) {
            return "{}";
        }
    }

    @PostMapping("/register")
    public ApiResponse<Map<String, Object>> register(@RequestBody Map<String, Object> body) {
        String toolCode = (String) body.getOrDefault("toolCode", "");
        String sideEffect = String.valueOf(body.getOrDefault("sideEffect", "NON_IDEMPOTENT"));
        if (!Set.of("NONE", "IDEMPOTENT", "NON_IDEMPOTENT").contains(sideEffect))
            return ApiResponse.error(400, "Invalid sideEffect declaration");
        String jsonSchema = toJsonString(body.getOrDefault("jsonSchema", "{}"));

        Integer count = jdbc.queryForObject(
                "SELECT COUNT(*) FROM tool_definition WHERE tenant_id = ? AND tool_code = ?",
                Integer.class, currentUser.tenantId(), toolCode
        );
        if (count != null && count > 0) {
            jdbc.update(
                    "UPDATE tool_definition SET tool_name=?, description=?, category=?, risk_level=?, rate_limit=?, " +
                            "timeout_seconds=?, json_schema=?::jsonb, side_effect=?, updated_at=NOW() WHERE tenant_id=? AND tool_code=?",
                    body.getOrDefault("toolName", ""),
                    body.getOrDefault("description", ""),
                    body.getOrDefault("category", "General"),
                    body.getOrDefault("riskLevel", "low"),
                    body.getOrDefault("rateLimit", 0),
                    body.getOrDefault("timeoutSeconds", 30),
                    jsonSchema,
                    sideEffect,
                    currentUser.tenantId(), toolCode
            );
        } else {
            jdbc.update(
                    "INSERT INTO tool_definition (tenant_id, tool_name, tool_code, description, category, risk_level, " +
                            "rate_limit, timeout_seconds, json_schema, side_effect, status) VALUES (?,?,?,?,?,?,?,?,?::jsonb,?,'active')",
                    currentUser.tenantId(),
                    body.getOrDefault("toolName", ""),
                    toolCode,
                    body.getOrDefault("description", ""),
                    body.getOrDefault("category", "General"),
                    body.getOrDefault("riskLevel", "low"),
                    body.getOrDefault("rateLimit", 0),
                    body.getOrDefault("timeoutSeconds", 30),
                    jsonSchema,
                    sideEffect
            );
        }
        return ApiResponse.ok(Map.of("toolCode", toolCode, "status", "registered"));
    }

    @GetMapping
    public ApiResponse<Page<Map<String, Object>>> list(Pageable pageable) {
        Long total = jdbc.queryForObject(
                "SELECT COUNT(*) FROM tool_definition WHERE tenant_id = ?", Long.class, currentUser.tenantId()
        );
        List<Map<String, Object>> tools = jdbc.queryForList(
                "SELECT * FROM tool_definition WHERE tenant_id = ? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                currentUser.tenantId(), pageable.getPageSize(), pageable.getOffset()
        );
        return ApiResponse.ok(new PageImpl<>(tools, pageable, total == null ? 0 : total));
    }
}
