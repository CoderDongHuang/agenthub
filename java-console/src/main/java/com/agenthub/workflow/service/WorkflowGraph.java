package com.agenthub.workflow.service;

import java.util.*;

/** Validates the persisted graph and resolves explicit upstream artifacts. */
final class WorkflowGraph {
    record Edge(String source, String target, String condition) {}
    final List<Map<String, Object>> nodes;
    final List<Edge> edges;

    WorkflowGraph(Map<String, Object> definition) {
        List<Map<String, Object>> declared = maps(definition.get("nodes"));
        Map<String, Map<String, Object>> byId = new LinkedHashMap<>();
        for (Map<String, Object> node : declared) {
            String id = id(node.get("id"));
            if (id.isBlank() || id.length() > 100 || byId.putIfAbsent(id, node) != null)
                throw new IllegalArgumentException("Node IDs must be unique, nonempty and at most 100 characters");
        }
        if (declared.isEmpty()) throw new IllegalArgumentException("Workflow has no executable nodes");
        edges = new ArrayList<>();
        if (definition.containsKey("edges")) {
            for (Map<String, Object> edge : maps(definition.get("edges")))
                edges.add(new Edge(id(edge.get("source")), id(edge.get("target")), id(edge.get("condition"))));
        } else {
            for (int i = 1; i < declared.size(); i++)
                edges.add(new Edge(id(declared.get(i - 1).get("id")), id(declared.get(i).get("id")), ""));
        }
        Map<String, Set<String>> dependencies = new LinkedHashMap<>();
        byId.keySet().forEach(key -> dependencies.put(key, new LinkedHashSet<>()));
        for (Edge edge : edges) {
            if (!byId.containsKey(edge.source()) || !byId.containsKey(edge.target()))
                throw new IllegalArgumentException("Edge references an unknown node");
            String type = id(byId.get(edge.source()).get("type"));
            if ("branch".equals(type) ? !Set.of("true", "false").contains(edge.condition()) : !edge.condition().isBlank())
                throw new IllegalArgumentException("Only branch edges require a true/false condition");
            dependencies.get(edge.target()).add(edge.source());
        }
        for (Map<String, Object> node : declared) {
            if ("branch".equals(id(node.get("type")))) {
                Map<String, Object> condition = map(node.get("condition"));
                if (id(condition.get("field")).isBlank() || !condition.containsKey("equals"))
                    throw new IllegalArgumentException("Branch requires condition.field and condition.equals");
            }
            Set<String> keys = new HashSet<>();
            for (Map<String, Object> ref : maps(node.get("inputRefs"))) {
                String source = id(ref.get("fromNodeId"));
                String key = id(ref.get("outputKey"));
                if (!byId.containsKey(source) || key.isBlank() || !keys.add(key))
                    throw new IllegalArgumentException("Input references require existing nodes and unique output keys");
                dependencies.get(id(node.get("id"))).add(source);
            }
        }
        nodes = new ArrayList<>();
        Set<String> visited = new HashSet<>();
        while (nodes.size() < declared.size()) {
            boolean progressed = false;
            for (Map<String, Object> node : declared) {
                String key = id(node.get("id"));
                if (!visited.contains(key) && visited.containsAll(dependencies.get(key))) {
                    nodes.add(node);
                    visited.add(key);
                    progressed = true;
                }
            }
            if (!progressed) throw new IllegalArgumentException("Workflow dependencies contain a cycle");
        }
    }

    boolean active(String nodeId, Map<String, Map<String, Object>> completed) {
        List<Edge> incoming = edges.stream().filter(edge -> edge.target().equals(nodeId)).toList();
        return incoming.isEmpty() || incoming.stream().anyMatch(edge -> {
            Map<String, Object> source = completed.get(edge.source());
            return source != null && (edge.condition().isBlank()
                    || edge.condition().equals(String.valueOf(source.get("branch"))));
        });
    }

    Set<String> dependencies(String nodeId) {
        Set<String> result = new LinkedHashSet<>();
        edges.stream().filter(edge -> edge.target().equals(nodeId)).forEach(edge -> result.add(edge.source()));
        nodes.stream().filter(node -> id(node.get("id")).equals(nodeId)).findFirst().ifPresent(node ->
                maps(node.get("inputRefs")).forEach(ref -> result.add(id(ref.get("fromNodeId")))));
        return result;
    }

    Map<String, Object> input(Map<String, Object> node, Map<String, Object> original,
                              Map<String, Map<String, Object>> completed) {
        List<Map<String, Object>> refs = maps(node.get("inputRefs"));
        if (refs.isEmpty()) return new LinkedHashMap<>(original);
        Map<String, Object> resolved = new LinkedHashMap<>();
        for (Map<String, Object> ref : refs) {
            String source = id(ref.get("fromNodeId"));
            String key = id(ref.get("outputKey"));
            Map<String, Object> output = completed.get(source);
            if (output == null || !output.containsKey(key))
                throw new DependencyMissingException("Missing upstream output " + source + "." + key);
            resolved.put(key, output.get(key));
        }
        return resolved;
    }

    static String id(Object value) { return value == null ? "" : value.toString(); }

    static Map<String, Object> map(Object value) {
        if (!(value instanceof Map<?, ?> raw)) throw new IllegalArgumentException("Expected an object");
        Map<String, Object> result = new LinkedHashMap<>();
        raw.forEach((key, item) -> result.put(String.valueOf(key), item));
        return result;
    }

    static List<Map<String, Object>> maps(Object value) {
        if (value == null) return List.of();
        if (!(value instanceof List<?> list)) throw new IllegalArgumentException("Expected an array");
        return list.stream().map(WorkflowGraph::map).toList();
    }

    static final class DependencyMissingException extends IllegalArgumentException {
        DependencyMissingException(String message) { super(message); }
    }
}
