package com.agenthub.platform.controller;

import com.agenthub.security.CurrentUser;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class WorkflowTransitionAuthorizationTest {
    final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    final CurrentUser user = mock(CurrentUser.class);
    final WorkspaceResourceController controller = new WorkspaceResourceController(jdbc, new ObjectMapper(), user, null, null, null, null);

    void prepare(long userId, String role) {
        when(user.tenantId()).thenReturn(7L);
        when(user.userId()).thenReturn(userId);
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken("user", "", List.of(new SimpleGrantedAuthority(role))));
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(List.of(Map.of(
                "status", "failed", "execution_owner", 2L, "workflow_owner", 3L)));
    }

    @AfterEach void clearContext() { SecurityContextHolder.clearContext(); }

    @Test void unrelatedMemberCannotRetryApproveCancelOrFail() {
        prepare(4L, "ROLE_USER");
        for (String action : List.of("retry", "approve", "reject", "cancel", "fail"))
            assertEquals(403, controller.transitionWorkflow(9L, Map.of("action", action, "confirmSideEffects", true)).getCode());
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test void initiatorOwnerAndAdministratorCanConfirmManualRetry() {
        for (long userId : List.of(2L, 3L, 4L)) {
            prepare(userId, userId == 4L ? "ROLE_ADMIN" : "ROLE_USER");
            assertEquals(200, controller.transitionWorkflow(9L, Map.of("action", "retry", "confirmSideEffects", true)).getCode());
        }
    }

    @Test void administratorCannotBypassTenantOrSideEffectConfirmation() {
        prepare(4L, "ROLE_ADMIN");
        assertEquals(409, controller.transitionWorkflow(9L, Map.of("action", "retry")).getCode());
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(List.of());
        assertEquals(404, controller.transitionWorkflow(9L, Map.of("action", "retry", "confirmSideEffects", true)).getCode());
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }
}
