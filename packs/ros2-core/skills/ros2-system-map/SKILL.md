---
name: ros2-system-map
description: Build and explore an offline static map of ROS 2 packages, nodes, topics, services, actions, interface definitions, and QoS findings in selected source trees.
---

# ROS 2 system map

Analyze only the source roots the user selected. This first version extracts package names, C++ and Python node implementations, statically written topic, service, and action endpoints, interface definitions, and QoS settings, then produces one self-contained HTML page. It does not launch processes or require ROS to be installed.

## Generate the map

Run the bundled, versioned renderer with Python 3.9 or later. Evidence links are relative to the HTML file, so preserve the relative source tree when moving or hosting the artifact:

```bash
python3 <path-to-this-skill>/scripts/build_static_map.py <source-root> <output.html>
```

The source root can be a ROS workspace or a package source tree. The script uses only the Python standard library and reads source files without modifying them. It includes only `.cpp`, `.cc`, `.cxx`, `.hpp`, `.h`, `.py`, `.msg`, `.srv`, and `.action` files. It skips directories that contain `COLCON_IGNORE`, such as colcon's `build/`, `install/`, and `log/`.

The static extractor recognizes:

- C++ and Python classes that inherit from a ROS `Node` or `LifecycleNode`, directly or through another class in the source root.
- Nodes created without a class: `rclpy.create_node("name")`, `rclcpp::Node::make_shared("name")`, and similar direct construction with a literal name.
- `create_publisher`, `create_subscription`, `create_service`, and `create_client` calls, in a class body or in C++ member functions defined outside it.
- Action servers and clients: `rclcpp_action::create_server` and `create_client`, and `ActionServer` and `ActionClient` from `rclpy.action`.
- Project helpers that pass their own name parameter to one of these calls, including helpers that call other helpers. Each call to the helper becomes an endpoint.
- `image_transport` publishers and subscribers, and `message_filters` subscribers.

A topic, service, or action name is resolved when it is a string literal or a constant that has one value in the source. For every other expression, `name` is `null` and `name_expression` holds the source text. Endpoints are associated with their containing class or node variable when the source structure supports that relationship. Other endpoints, such as a plugin that uses its parent's node, are listed in `unattributed`. An interface name is normalised to a form such as `std_msgs/msg/String` in `interface_type` when the source states it in full, imports it, or gives it one `using` or `typedef` alias. Otherwise `interface_type` is `null` and `interface` holds the source text. The top-level `interfaces` list holds the text of each definition in the source root; an interface without a definition there is `external`.

Each topic endpoint has `qos.settings`. Each setting has a value, its source text and location, and a provenance:

- `explicit`: the source writes the value.
- `profile`: the value comes from a predefined profile that the source names, such as `rclcpp::SensorDataQoS`.
- `default`: the source does not write the value, so the ROS default applies. The profile values are those of ROS 2 Humble.
- `unknown`: the source does not establish the value, for example a node parameter, a C++ class member that is not a constant, a value that differs between branches, or a variable that another function can change.
- `not used`: the depth of a keep-all history.

The embedded graph records both a schema version and renderer version.

## Read and report the result

- Open the generated HTML directly in a browser; it embeds graph data and all styling and interaction code.
- The canvas draws each shared topic, service or action once, between its endpoints, so many publishers and subscribers do not hide each other. Nodes without connections are below, grouped by package.
- Select a node to see its package, implementation evidence, and endpoints. Select a topic to see all its endpoints and connections. Select a line, or a connection in the panel, to see its two endpoints, findings, interface definition, QoS settings, and source evidence. Service and action lines go from client to server.
- The overview lists each connection that has an error or a warning, and its topic shows the number on the canvas.
- Search finds nodes, packages, topics, services and actions by name, also those without a connection. The Help button lists the mouse and keyboard controls.
- Treat source locations and literal names as extracted facts. A missing edge means the static extractor did not establish a matching pair; it does not prove that no runtime communication exists.
- Connections compare topic names in the root namespace, so `chat` matches `/chat`. Launch namespaces and remappings can change this at runtime. Private `~/` topics are listed on their node but never connected.
- Each connection has `findings`. An `error` means that the endpoints cannot communicate: incompatible QoS by the DDS request/offered rules, or different interface types with the same name. A `warning` means compatible QoS with unequal settings, which includes a different history depth. An `incomplete` finding names the facts that are missing; do not report it as an error or as compatible.
- QoS override parameters can change settings at runtime. The map shows the values in the source.
- The script prints a warning for each Python file it cannot parse. Report those files as not analyzed.
- Report unresolved names and unattributed endpoints when you describe a node or the system. The page shows the number of unresolved names on each node, and a button above the details panel lists the endpoints without a known node.
- Report unsupported or unresolved constructs as unknown. Do not infer names, interface fields, QoS values, endpoints, or node identity to fill gaps.
- The generated graph is also available as JSON in the page's `graph-data` script element.

## Scope and limitations

This version covers the static communication graph only. It does not yet resolve launch files, remappings, parameters, runtime snapshots, symbol indexes, or map revision comparisons. Names from parameters, loops, or other expressions stay unresolved. Python class boundaries use Python's AST; C++ boundaries use brace matching, so macros and unusual C++ syntax may remain unrecognized. Classes are matched by name without namespace, and classes with the same name in one package become one node. The QoS of services and actions is not read. A creation method that Python code stores in a variable and calls later is not recognised. Type adapters are not resolved to their ROS type, and the services that ROS adds to each node are not listed. Generic publishers and subscriptions, `tf2_ros` broadcasters and listeners, and the camera info topics of `image_transport` camera calls are not extracted.

Use [the feature spec](spec.md) and [glossary](CONTEXT.md) for the planned complete system-map behavior. Follow-up work is tracked in [issues](issues/).
