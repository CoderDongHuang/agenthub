package com.agenthub.workflow.service;

import org.junit.jupiter.api.Test;
import org.springframework.mock.env.MockEnvironment;
import static org.junit.jupiter.api.Assertions.*;

class WorkflowFailureInjectionTest {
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
