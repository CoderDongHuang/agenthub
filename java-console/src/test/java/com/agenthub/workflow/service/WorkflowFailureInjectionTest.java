package com.agenthub.workflow.service;

import org.junit.jupiter.api.Test;
import org.springframework.mock.env.MockEnvironment;
import static org.junit.jupiter.api.Assertions.*;

class WorkflowFailureInjectionTest {
    @org.springframework.context.annotation.Configuration
    @org.springframework.web.servlet.config.annotation.EnableWebMvc
    @org.springframework.context.annotation.Import({WorkflowDrillController.class, WorkflowFailureInjection.class})
    static class DrillMvc {}

    @Test void drillRouteIsAbsentInProductionAndWhenDisabled() throws Exception {
        for (String profile : new String[]{"prod", "production", "dev", "test"}) {
            try (var context = new org.springframework.web.context.support.AnnotationConfigWebApplicationContext()) {
                context.setServletContext(new org.springframework.mock.web.MockServletContext());
                context.getEnvironment().setActiveProfiles(profile);
                boolean enabled = profile.equals("test");
                org.springframework.test.context.support.TestPropertySourceUtils.addInlinedPropertiesToEnvironment(context,
                        "diagnostics.failure-injection.enabled=" + enabled, "diagnostics.failure-injection.nodes.result=TIMEOUT");
                context.register(DrillMvc.class);
                context.refresh();
                var mvc = org.springframework.test.web.servlet.setup.MockMvcBuilders.webAppContextSetup(context).build();
                var result = mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                        .post("/api/workspace/diagnostic-drill").param("nodeId", "result")).andReturn().getResponse();
                assertEquals(enabled ? 200 : 404, result.getStatus());
                if (enabled) assertTrue(result.getContentAsString().contains("TIMEOUT"));
            }
        }
    }
    @Test void drillIsOptInAndDoesNotUseAnExecutionWorker() {
        var env = new MockEnvironment().withProperty("diagnostics.failure-injection.nodes.result", "TIMEOUT");
        env.setActiveProfiles("test");
        var drill = new WorkflowDrillController(new WorkflowFailureInjection(true, env));
        var data = drill.run("result").getData();
        assertEquals(true, data.get("sandbox"));
        assertEquals("TIMEOUT", data.get("errorType"));
        assertEquals(409, drill.run("absent").getCode());
    }
    @Test void rejectsProductionMixedAndUnspecifiedProfiles() {
        for (String[] profiles : new String[][] { {}, {"prod"}, {"production"}, {"dev", "prod"} }) {
            MockEnvironment env = new MockEnvironment();
            env.setActiveProfiles(profiles);
            assertThrows(IllegalStateException.class, () -> new WorkflowFailureInjection(true, env));
        }
    }

    @Test void disabledInjectionIgnoresConfiguredFailures() throws Exception {
        MockEnvironment env = new MockEnvironment().withProperty("diagnostics.failure-injection.nodes.a", "TIMEOUT");
        new WorkflowFailureInjection(false, env).check("a");
    }

    @Test void devAndTestRequireExplicitOptInAndTargetedNode() throws Exception {
        MockEnvironment env = new MockEnvironment().withProperty("diagnostics.failure-injection.nodes.a", "TIMEOUT");
        env.setActiveProfiles("test");
        WorkflowFailureInjection injection = new WorkflowFailureInjection(true, env);
        injection.check("other");
        assertThrows(java.util.concurrent.TimeoutException.class, () -> injection.check("a"));
    }
}
