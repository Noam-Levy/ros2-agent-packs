# ROS 2 Agent Packs Context

This glossary defines terms used by the proposed `ros2-system-map` skill and its generated map.

## System map

**ROS 2 system map**:
An interactive HTML view of one or more selected ROS 2 source repositories, their configured ROS entities, and their code structure. A map may include a separately labeled runtime snapshot.

**Source boundary**:
The repositories selected for analysis, including explicitly added external package sources. Anything outside this boundary is shown as external unless its source is added.

**External package source**:
A read-only package source added by local path or Git URL at a selected revision. Version declarations found in manifests are evidence and candidate suggestions, not implicit source selection.

## ROS graph

**Node implementation**:
The source-level implementation of a ROS node, including the code and symbols that define its behavior.

**Node instance**:
A configured or observed instance of a node, with its namespace, remappings, parameters, and launch or runtime context. A node instance is linked to its implementation when that relationship can be established.

**Static topology**:
ROS entities and connections inferred from source, package metadata, launch descriptions, and configuration without observing a running system.

**Runtime snapshot**:
An optional observation of a running ROS graph, labeled with the environment and capture time. It supplements static topology and does not silently replace it.

**Map revision**:
A generated map tied to a particular source revision and analysis time. A later invocation can compare its map revision with the last available revision.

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
An incompatible publisher/subscriber QoS pairing is an error; a compatible pairing with unequal QoS settings is a warning. Each endpoint's settings retain their evidence source.

**Setting provenance**:
How a QoS setting got its value: written in source, taken from a named profile, or left at the ROS default. A setting that source does not establish is unknown.

## Code structure

**Workspace symbol index**:
The source-level index of every function and class in the selected workspace repositories, connected to its containing files and discoverable code relationships.

**Symbol description**:
A concise model-generated explanation of a function or class included in the generated map. Every indexed symbol receives a description during map generation; deeper explanations may be requested later.

**Map presentation**:
The renderer-owned visual style and deterministic layout of a system map. Model-generated descriptions supply content and do not define the page's styling.

**Map presentation**:
The renderer-owned visual style and deterministic layout of a system map. Model-generated descriptions supply content and do not define the page's styling.
