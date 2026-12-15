package com.agenthub.tool.controller;

import com.agenthub.security.CurrentUser;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class ToolSideEffectTest {
    @Test void rejectsUnknownPolicyBeforeDatabaseWrite() {
        JdbcTemplate jdbc = mock(JdbcTemplate.class);
        var controller = new ToolController(jdbc, mock(CurrentUser.class));
        assertEquals(400, controller.register(Map.of("toolCode", "send", "sideEffect", "safe")).getCode());
        verifyNoInteractions(jdbc);
    }

    @Test void defaultsToNonIdempotentAndPersistsExplicitPoliciesOnUpdates() {
        JdbcTemplate jdbc = mock(JdbcTemplate.class);
        CurrentUser user = mock(CurrentUser.class);
        when(user.tenantId()).thenReturn(7L);
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class))).thenReturn(0, 1);
        List<List<Object>> writes = new ArrayList<>();
        when(jdbc.update(anyString(), any(Object[].class))).thenAnswer(invocation -> {
            writes.add(Arrays.asList(invocation.getArguments()));
            return 1;
        });
        var controller = new ToolController(jdbc, user);
        assertEquals(200, controller.register(Map.of("toolCode", "send")).getCode());
        assertEquals(200, controller.register(Map.of("toolCode", "read", "sideEffect", "NONE")).getCode());
        assertTrue(writes.getFirst().contains("NON_IDEMPOTENT"));
        assertTrue(writes.get(1).contains("NONE"));
        assertTrue(writes.get(1).getFirst().toString().contains("side_effect=?"));
    }
}
