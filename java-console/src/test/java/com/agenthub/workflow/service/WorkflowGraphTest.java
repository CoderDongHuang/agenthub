package com.agenthub.workflow.service;

import org.junit.jupiter.api.Test;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;

class WorkflowGraphTest {
    private Map<String, Object> node(String id) { return Map.of("id", id, "type", "output"); }

    @Test void ordersByEdgesAndInputReferences() {
        Map<String, Object> consumer = Map.of("id", "b", "inputRefs", List.of(Map.of("fromNodeId", "a", "outputKey", "result")));
        WorkflowGraph graph = new WorkflowGraph(Map.of("nodes", List.of(consumer, node("a")), "edges", List.of()));
        assertEquals("a", graph.nodes.getFirst().get("id"));
        assertEquals(Map.of("result", "artifact"), graph.input(consumer, Map.of("message", "original"), Map.of("a", Map.of("result", "artifact"))));
    }

    @Test void missingArtifactsNeverFallBackToOriginalInput() {
        Map<String, Object> consumer = Map.of("id", "b", "inputRefs", List.of(Map.of("fromNodeId", "a", "outputKey", "result")));
        WorkflowGraph graph = new WorkflowGraph(Map.of("nodes", List.of(node("a"), consumer)));
        assertThrows(WorkflowGraph.DependencyMissingException.class, () -> graph.input(consumer, Map.of("result", "original"), Map.of("a", Map.of())));
    }

    @Test void branchesActivateOnlyMatchingPathsAndSkipDescendants() {
        WorkflowGraph graph = new WorkflowGraph(Map.of("nodes", List.of(Map.of("id", "gate", "type", "branch", "condition", Map.of("field", "ok", "equals", true)), node("yes"), node("no"), node("child")), "edges", List.of(Map.of("source", "gate", "target", "yes", "condition", "true"), Map.of("source", "gate", "target", "no", "condition", "false"), Map.of("source", "no", "target", "child"))));
        Map<String, Map<String, Object>> outputs = Map.of("gate", Map.of("branch", true));
        assertTrue(graph.active("yes", outputs));
        assertFalse(graph.active("no", outputs));
        assertFalse(graph.active("child", outputs));
    }

    @Test void rejectsCyclesUnknownEdgesAndDuplicateIds() {
        assertThrows(IllegalArgumentException.class, () -> new WorkflowGraph(Map.of("nodes", List.of(node("a"), node("a")))));
        assertThrows(IllegalArgumentException.class, () -> new WorkflowGraph(Map.of("nodes", List.of(node("a")), "edges", List.of(Map.of("source", "a", "target", "missing")))));
        assertThrows(IllegalArgumentException.class, () -> new WorkflowGraph(Map.of("nodes", List.of(node("a"), node("b")), "edges", List.of(Map.of("source", "a", "target", "b"), Map.of("source", "b", "target", "a")))));
    }

    @Test void legacyDefinitionsRetainTheirSequentialOrder() {
        WorkflowGraph graph = new WorkflowGraph(Map.of("nodes", List.of(node("a"), node("b"))));
        assertEquals(1, graph.edges.size());
        assertFalse(graph.active("b", Map.of()));
        assertTrue(graph.active("b", Map.of("a", Map.of("result", "ok"))));
    }
}
