---
name: ros2-system-map
description: Build and explore an offline static map of ROS 2 packages, nodes, topics, services, actions, interface definitions, QoS findings, launch configuration, and code symbols in selected source trees.
---

# ROS 2 system map

Analyze only the source roots the user selected. This first version extracts package names, C++ and Python node implementations, statically written topic, service, and action endpoints, interface definitions, QoS settings, launch files with the node instances they configure, and an index of functions and classes, then produces one self-contained HTML page. It does not launch processes or require ROS to be installed.

## Generate the map

Run the bundled, versioned renderer with Python 3.9 or later. Evidence links are relative to the HTML file, so preserve the relative source tree when moving or hosting the artifact:

```bash
python3 <path-to-this-skill>/scripts/build_static_map.py <source-root> <output.html>
```

The source root can be a ROS workspace or a package source tree. The script uses only the Python standard library and reads source files without modifying them. It reads `.cpp`, `.cc`, `.cxx`, `.hpp`, `.h`, `.py`, `.msg`, `.srv`, and `.action` files, XML and YAML launch files, `CMakeLists.txt`, `setup.py`, and `package.xml`. It skips directories that contain `COLCON_IGNORE`, such as colcon's `build/`, `install/`, and `log/`.

Test code is not included, and the page does not mention it. This is test code:

- Everything in a directory named `test` or `tests` below the source root.
- A C++ file with two of these three: the first or last word of its name is `test` or `tests`; it includes GoogleTest, GoogleMock, Catch2, or doctest; it contains a `TEST` or `MOCK_METHOD` macro.
- A Python file whose first or last word is `test` or `tests`, when it imports `pytest`, `unittest`, or a launch test package, or when it defines a `test_` function and is not a program with a `main`. Also `conftest.py`, and a file that defines `generate_test_description`.
- A package whose name ends in `_tests`, whatever it builds. Also a package with the word `test`, `tests`, or `testing` in its name, when it builds everything inside `if(BUILD_TESTING)`, or is a Python package in which each module is a test.

A name alone is not enough for a file: `test_bench_driver.cpp` without a test framework is included. If the selected source root is itself test code (a directory named `test` or `tests`, or a place inside a test directory or a test package), everything in it is read. The command warns when code in the map can use a file of test code. What such a file defines stays unresolved or external; report these warnings.

The static extractor recognizes:

- C++ and Python classes that inherit from a ROS `Node` or `LifecycleNode`, directly or through another class in the source root. A project class that is itself named `Node` or `LifecycleNode` is not a ROS node unless it inherits from one.
- Nodes created without a class: `rclpy.create_node("name")`, `rclcpp::Node::make_shared("name")`, and similar direct construction with a literal name. Their endpoints are attributed when source shows the variable that holds the node.
- `create_publisher`, `create_subscription`, `create_service`, and `create_client` calls, in a class body or in C++ member functions defined outside it.
- Action servers and clients: `rclcpp_action::create_server` and `create_client`, and `ActionServer` and `ActionClient` from `rclpy.action`.
- Project helpers that pass their own name parameter to one of these calls, including helpers that call other helpers. Each call to the helper becomes an endpoint.
- `image_transport` publishers and subscribers, and `message_filters` subscribers.

Each node implementation is one node. A node id is `package/Name`. When a package declares the same name in more than one file, each id also has the file, relative to the package: `package/Name@src/file.cpp`, and `file` holds that path. Adding or removing such a file can therefore change the id of the other node. Members that a source file implements belong to the class in the header that it includes; if two classes are possible, the endpoints are in `unattributed`.

A topic, service, or action name is resolved when it is a string literal or a constant that has one value in the source. For every other expression, `name` is `null` and `name_expression` holds the source text. Endpoints are associated with their containing class or node variable when the source structure supports that relationship. Other endpoints, such as a plugin that uses its parent's node, are listed in `unattributed`. An interface name is normalised to a form such as `std_msgs/msg/String` in `interface_type` when the source states it in full, imports it, or gives it one `using` or `typedef` alias. Otherwise `interface_type` is `null` and `interface` holds the source text. The top-level `interfaces` list holds the text of each definition in the source root; an interface without a definition there is `external`.

Each topic endpoint has `qos.settings`. Each setting has a value, its source text and location, and a provenance:

- `explicit`: the source writes the value.
- `profile`: the value comes from a predefined profile that the source names, such as `rclcpp::SensorDataQoS`.
- `default`: the source does not write the value, so the ROS default applies. The profile values are those of ROS 2 Humble.
- `unknown`: the source does not establish the value, for example a node parameter, a C++ class member that is not a constant, a value that differs between branches, or a variable that another function can change.
- `not used`: the depth of a keep-all history.

The embedded graph records both a schema version and renderer version.

## Describe the symbols

The script does not call a model. You, the agent that runs this skill, write one concise description for each function and class. A map is complete only when the command reports `0 of N symbols have no description`.

1. If the user has an earlier page of the same source root, add `--earlier <earlier.html>` to each command below. It can be the same file as the output. The command reuses the description of each symbol whose code is unchanged, so only new and changed symbols remain. Write the list of symbols that need a description:

   ```bash
   python3 <path-to-this-skill>/scripts/build_static_map.py <source-root> <output.html> --undescribed todo.json
   ```

   Each entry has `id`, `kind`, `name`, `path` (relative to the source root), `line`, and `end_line`.
2. Take a batch of about 50 entries from `todo.json`, and keep the entries of one file together. Read the source lines of each entry. Write one sentence that says what the symbol does, from the source and not from its name alone. Save the batch as a JSON object in a new file: `{"<id>": "<description>"}`. Use plain text; the page shows markup as text.
3. Run the command again with all batches so far. `todo.json` then holds only the remaining symbols:

   ```bash
   python3 <path-to-this-skill>/scripts/build_static_map.py <source-root> <output.html> --undescribed todo.json --descriptions batches/*.json
   ```

4. Repeat steps 2 and 3 until no symbol remains. Batches do not depend on each other, so several agents can write them in parallel. If you stop early, report the number that the command prints.

The page labels each description as model inferred, and marks each symbol that has none. A description never changes layout or style. Ids hold the file path and the qualified name, not the content: when the source of a symbol changes, write its description again, and do not pass its old batch. The command warns about descriptions of symbols that no longer exist.

With `--earlier`, a symbol is unchanged when its file path, qualified name, and code are the same. Comments, line breaks, spacing, and moved lines do not count as a change. Python docstrings, decorators, and a change anywhere inside a class or an outer function do count. In a C++ file where an `#if` branch opens or closes a brace that the branch does not match, any change in the file counts. A description in `--descriptions` replaces a reused one. A page from a version that did not record the code of symbols is refused.

## Launch configuration

- A node implementation (`nodes`) and a node instance (`instances`) are separate entities. An instance links to an implementation only through evidence: package and executable or plugin, then `CMakeLists.txt`, the component registration or `setup.py`, then the class that the program constructs. Without this evidence, `implementation_note` gives the reason.
- A launch file is recognized by its content. Python launch files are read from their syntax tree and never run. XML files are read in full. YAML files are read only in simple block style; every other YAML entry is listed as unresolved. A launch file that cannot be parsed stays in the map with that reason.
- A setting has `value`, `default`, and `expression`. `value` is `null` when source does not prove it. `default` is the value that applies if nobody overrides the launch arguments; report it as a default, not as a fact.
- Remappings, parameters, parameter files, conditions, loops, and the namespaces that a group pushes are recorded on each instance. The page also shows which launch files include the file of an instance, with the arguments. These are not applied to topic names or connections.
- Parameter files are linked, but their values are not read.
- One launch action gives one instance for each place that uses it. An instance in a loop is one entry with its loop. `traced` is false when no launch description was found that uses the action.
- Processes that may or may not be nodes, actions that a helper from another file or an unknown class creates, and elements that the script does not interpret, are listed in `launch_files[].unresolved`.
- An executable that the build files declare more than once, for example in two branches, is not linked. The same applies when its source list depends on a CMake condition. In C++, the map follows `main()` into the free functions of its file, not into methods.

## Read and report the result

- Open the generated HTML directly in a browser; it embeds graph data and all styling and interaction code.
- The canvas draws each shared topic, service or action once, between its endpoints, so many publishers and subscribers do not hide each other. Nodes without connections are below, grouped by package.
- Select a node to see its description, package, implementation evidence, endpoints, node instances from launch files, and code. Select a topic to see all its endpoints and connections. Select a line, or a connection in the panel, to see its two endpoints, findings, interface definition, QoS settings, and source evidence. Service and action lines go from client to server.
- The overview lists each connection that has an error or a warning, and its topic shows the number on the canvas.
- The Launch files and Code buttons above the details panel list all launch files and all functions and classes.
- Search finds nodes, packages, topics, services, actions, launch files, node instances, functions and classes by name, also those without a connection. The Help button lists the mouse and keyboard controls.
- Treat source locations and literal names as extracted facts. A missing edge means the static extractor did not establish a matching pair; it does not prove that no runtime communication exists.
- Connections compare topic names in the root namespace, so `chat` matches `/chat`. Two endpoints of the same node are listed on the node but not connected. Launch namespaces and remappings can change this at runtime. Private `~/` topics are listed on their node but never connected.
- Each connection has `findings`. An `error` means that the endpoints cannot communicate: incompatible QoS by the DDS request/offered rules, or different interface types with the same name. A `warning` means compatible QoS with unequal settings, which includes a different history depth. An `incomplete` finding names the facts that are missing; do not report it as an error or as compatible.
- QoS override parameters can change settings at runtime. The map shows the values in the source.
- The script prints a warning for each Python file it cannot parse. Report those files as not analyzed.
- Report unresolved names and unattributed endpoints when you describe a node or the system. The page shows the number of unresolved names on each node, and a button above the details panel lists the endpoints without a known node.
- Report unsupported or unresolved constructs as unknown. Do not infer names, interface fields, QoS values, endpoints, or node identity to fill gaps.
- The generated graph is also available as JSON in the page's `graph-data` script element.

## Scope and limitations

This version covers static communication, launch configuration, and code symbols. It does not yet cover runtime snapshots or map revision comparisons, and it does not apply remappings, namespaces, or parameters to topic, service, and action names. Names from parameters, loops, or other expressions stay unresolved. Python class boundaries use Python's AST; C++ boundaries use brace matching, so macros and unusual C++ syntax may remain unrecognized. Classes are matched by name without namespace, and classes with the same name in one file become one node. The QoS of services and actions is not read. A creation method that Python code stores in a variable and calls later is not recognised. Type adapters are not resolved to their ROS type, and the services that ROS adds to each node are not listed. Generic publishers and subscriptions, `tf2_ros` broadcasters and listeners, and the camera info topics of `image_transport` camera calls are not extracted.

The symbol index holds every Python function and class, every C++ class and function that has a body, and every pure virtual function. It does not hold other C++ functions without a body in the source root, lambdas, or code that a macro generates. `calls` holds only the calls that source proves. A call through an object of unknown type, or to an overloaded name, is in `unresolved_calls` with its source line. A call to a name that no symbol in the source root has is not listed. The launch reader does not follow groups that change later actions (`scoped=False`), and does not read remappings inside `arguments` or `ros_arguments`; the raw text is shown.

Use [the feature spec](spec.md) and [glossary](CONTEXT.md) for the planned complete system-map behavior. Follow-up work is tracked in [issues](issues/).
