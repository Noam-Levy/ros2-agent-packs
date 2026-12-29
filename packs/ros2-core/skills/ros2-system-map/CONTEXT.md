# ROS 2 Agent Packs Context

This glossary defines terms used by the proposed `ros2-system-map` skill and its generated map.

## System map

**ROS 2 system map**:
An interactive HTML view of one or more selected ROS 2 source repositories, their configured ROS entities, and their code structure. A map may include a separately labeled runtime snapshot.

**Source boundary**:
The repositories selected for analysis, without their test code, plus the external package sources that were read. Anything outside this boundary is shown as external.

**External package source**:
The parts of a package outside the selected repositories that the selected code uses, such as its interface definitions and launched nodes, read at one fixed revision. Version declarations found in manifests are evidence and candidate suggestions, not implicit source selection. _Avoid_: dependency clone, vendored package.

**Test code**:
Source that exists only to test the system: test directories, test files, and packages made for tests. It is outside the source boundary.

## ROS graph

**Node implementation**:
The source-level implementation of a ROS node, including the code and symbols that define its behavior.

**Node instance**:
A configured or observed instance of a node, with its namespace, remappings, parameters, and launch or runtime context. A node instance is linked to its implementation when that relationship can be established.

**Static topology**:
ROS entities and connections inferred from source, package metadata, launch descriptions, and configuration without observing a running system.

**Runtime snapshot**:
An optional observation of a running ROS graph, labeled with the environment and capture time. It is taken on the computer that generates the map. It supplements static topology and does not silently replace it.

**Final name**:
The full name of a node, topic, service, or action after launch namespaces, remappings, and parameter values are applied. _Avoid_: resolved name, real name.

**Launch view**:
The node instances that one launch file starts when it is run by itself, directly and through its includes, connected by their final names. A top-level launch file is one that no other launch file in the source boundary includes.

**Runtime-only node**:
An observed node whose full name does not equal the full name of any node instance in the static topology. It is shown in its own group and is never matched by similarity.

**Map revision**:
A generated map tied to a particular source revision and analysis time. A later invocation can compare its map revision with an earlier one, which the user supplies as its generated page.

**Potential impact**:
The parts of a system that depend on a changed part through relations that the source proves, directly or in more steps. It is not a proof that behavior breaks. _Avoid_: breakage, affected parts.

**Target environment**:
The ROS distribution and relevant environment context used to interpret one map revision. A revision has one labeled target environment; another distribution or configuration produces another revision.

**Evidence provenance**:
The origin of a map fact or finding, such as source/config extraction, runtime observation, or model inference. Provenance is visible so users can judge confidence and verify the underlying evidence.

**Flow trace**:
A user-requested path through known ROS entities and related code, with each step linked to its supporting evidence. It is not an automatically asserted end-to-end behavior.

**Communication connection**:
A selectable, directional visual relationship between ROS endpoints. The overview may render a direct connection while the underlying model retains the shared topic, service, or action entity and its endpoint roles.

**Runtime graph metadata**:
Observed names, namespaces, endpoint roles, interface types, and QoS from a running ROS graph. A runtime snapshot does not include topic message payloads.

**QoS finding**:
An incompatible publisher/subscriber QoS pairing is an error; a compatible pairing with unequal QoS settings, other than queue depth, is a warning. Each endpoint's settings retain their evidence source.

**Setting provenance**:
How a QoS setting got its value: written in source, taken from a named profile, or left at the ROS default. A setting that source does not establish is unknown.

## Code structure

**Workspace symbol index**:
The source-level index of every function and class in the source boundary, connected to its containing files and discoverable code relationships.

**Symbol description**:
A concise model-generated explanation of a function or class included in the generated map. Every indexed symbol has a description, written during map generation or reused from an earlier map when the symbol's code is unchanged; deeper explanations may be requested later.

**Map presentation**:
The renderer-owned visual style and deterministic layout of a system map. Model-generated descriptions supply content and do not define the page's styling.
