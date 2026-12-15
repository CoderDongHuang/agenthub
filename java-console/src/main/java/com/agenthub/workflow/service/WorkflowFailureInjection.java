package com.agenthub.workflow.service;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Component;
import java.util.Arrays;
import java.util.Set;
import java.util.concurrent.TimeoutException;

@Component
public class WorkflowFailureInjection {
    private final boolean enabled;
    private final Environment environment;

    public WorkflowFailureInjection(@Value("${diagnostics.failure-injection.enabled:false}") boolean enabled,
                                    Environment environment) {
        this.enabled = enabled;
        this.environment = environment;
        Set<String> profiles = Set.copyOf(Arrays.asList(environment.getActiveProfiles()));
        if (enabled && (profiles.isEmpty() || !Set.of("dev", "test").containsAll(profiles)))
            throw new IllegalStateException("Failure injection requires exclusively dev/test profiles");
    }

    public void check(String nodeId) throws TimeoutException {
        if (!enabled) return;
        String type = environment.getProperty("diagnostics.failure-injection.nodes." + nodeId, "");
        switch (type) {
            case "" -> { }
            case "TIMEOUT" -> throw new TimeoutException("Simulated node timeout");
            case "DEPENDENCY_MISSING" -> throw new WorkflowGraph.DependencyMissingException("Simulated missing input");
            case "VALIDATION_ERROR" -> throw new IllegalArgumentException("Simulated invalid output");
            case "POLICY_REJECTED" -> throw new SecurityException("Simulated policy rejection");
            default -> throw new IllegalArgumentException("Unsupported failure injection type");
        }
    }
}
