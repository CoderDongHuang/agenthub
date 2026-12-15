package com.agenthub.workflow.service;

import org.junit.jupiter.api.Test;
import org.springframework.mock.env.MockEnvironment;
import static org.junit.jupiter.api.Assertions.*;

class WorkflowFailureInjectionTest {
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
