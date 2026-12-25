---
name: ros2-system-map
description: Build and explore an offline static map of ROS 2 packages, nodes, and topic communication in selected source trees.
---

# ROS 2 system map

Analyze only the source roots the user selected. This first version extracts package names, C++ and Python node implementations, and statically written publisher/subscriber topic endpoints, then produces one self-contained HTML page. It does not launch processes or require ROS to be installed.

## Generate the map

Run the bundled, versioned renderer with Python 3.9 or later. Evidence links are relative to the HTML file, so preserve the relative source tree when moving or hosting the artifact:

```bash
python3 <path-to-this-skill>/scripts/build_static_map.py <source-root> <output.html>
```

The source root can be a ROS workspace or a package source tree. The script uses only the Python standard library and reads source files without modifying them. It includes only `.cpp`, `.cc`, `.cxx`, `.hpp`, `.h`, and `.py` files. The static extractor recognizes ROS node classes inheriting from `rclcpp::Node`/`Node` or Python `Node`, plus calls to `create_publisher`, `create_subscription`, `create_publisher<T>`, and `create_subscription<T>` with literal topic names. Endpoints are associated with their containing class when the source structure supports that relationship. The embedded graph records both a schema version and renderer version.

## Read and report the result

- Open the generated HTML directly in a browser; it embeds graph data and all styling and interaction code.
- Select a node to see its package, implementation evidence, and recognized topic endpoints. Select a directional edge to see the topic, publisher, subscriber, interface types, and source evidence.
- Treat source locations and literal names as extracted facts. A missing edge means the static extractor did not establish a matching pair; it does not prove that no runtime communication exists.
- Report unsupported or unresolved constructs as unknown. Do not infer topic names, endpoints, or node identity to fill gaps.
- The generated graph is also available as JSON in the page's `graph-data` script element.

## Scope and limitations

This version covers the static topic graph only. It does not yet resolve launch files, remappings, parameters, services, actions, runtime snapshots, QoS, symbol indexes, or map revision comparisons. Dynamic topic expressions and non-literal names are not extracted. Python class boundaries use Python's AST; C++ class boundaries use brace matching, so macros and unusual C++ syntax may remain unrecognized.

Use [the feature spec](spec.md) and [glossary](CONTEXT.md) for the planned complete system-map behavior. Follow-up work is tracked in [issues](issues/).
