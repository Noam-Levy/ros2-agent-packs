Status: ready-for-agent

## Problem Statement

ROS 2 workspaces spread system behavior across packages, launch files, node implementations, interfaces, and configuration. New developers and maintainers must reconstruct these relationships by searching source and running separate tools, and it is hard to see how a code change may affect the wider system.

## Solution

Add a `ros2-system-map` skill to the `ros2-core` pack. When invoked, it analyzes one or more selected ROS 2 source repositories and produces a self-contained interactive HTML map. The map starts with ROS communication topology and lets users explore node implementations and instances, code symbols, launch/configuration, interfaces, QoS, evidence, and change impact.

Static analysis is the baseline. Users may add an optional, read-only runtime graph snapshot from an already-running system. The page keeps static and runtime evidence distinct and can compare them. It can be opened offline or hosted as a static page. A coding agent can query its embedded graph data through the skill; the page itself does not require an agent bridge.

## User Stories

1. As a new developer, I want to see the workspace's ROS nodes and communication paths, so that I can understand the system before reading implementation details.
2. As a maintainer, I want to focus on a node and see its implementation, launch instances, configuration, and code structure, so that I can trace behavior across source and deployment configuration.
3. As a maintainer, I want every C++ and Python function and class indexed with its location, relationships, and concise explanation, so that I can explore the codebase from the map. Test code is not included.
4. As a developer, I want to select a communication connection and inspect its topic, service, or action details, so that I can understand the contract and endpoints involved.
5. As a developer, I want topic message definitions and service/action interfaces linked from the map, so that I can inspect the data contract.
6. As a maintainer, I want each publisher and subscriber's QoS shown with its evidence source, so that I can understand delivery behavior.
7. As a maintainer, I want incompatible publisher/subscriber QoS pairings marked as errors and compatible but unequal settings marked as warnings, so that actual incompatibilities are distinguished from noteworthy differences.
8. As a developer, I want source-derived topology and runtime-observed graph metadata shown as distinct layers, so that declared structure is not confused with a running system snapshot.
9. As a developer, I want a runtime snapshot to include names, namespaces, endpoint roles, interface types, QoS, environment, and capture time without message payloads, so that I can compare a running graph safely with source-derived topology.
10. As a maintainer, I want unresolved launch substitutions and dynamic names shown with their source and unresolved status, so that the map does not present guesses as facts.
11. As a maintainer, I want every map fact and finding labeled as source/config extracted, runtime observed, or model inferred, so that I can judge and verify the evidence.
12. As a maintainer, I want static findings linked to source evidence and runtime findings linked to snapshot evidence, so that I can investigate reported problems.
13. As a maintainer, I want to ask the skill for a specific process trace across ROS entities and code, so that I can review or explain that flow without the map inventing unrequested end-to-end behavior.
14. As a maintainer, I want a later map revision compared with an earlier map that I supply, so that I can see changed packages, symbols, connections, and potentially affected parts of the system.
15. As a maintainer, I want change-impact paths to show why an item is potentially affected, so that the map does not claim that a change will definitely break behavior.
16. As a developer, I want the parts of an external package that my code uses, such as message definitions and launched nodes, read at a fixed revision, so that I can follow my system across the package boundary.
17. As a developer, I want the skill to find dependency-version declarations in package metadata and build/dependency files and present candidates with their evidence, so that I can choose the matching external source revision without hiding conflicts.
18. As a developer, I want external package sources treated as read-only inputs, so that mapping them does not modify those repositories.
19. As a team, I want the HTML to be self-contained and static-hostable, so that teammates can browse the map without a server, network access, or an agent session.
20. As a maintainer, I want the coding agent to query the map's embedded graph data, so that I can ask follow-up questions and receive relevant map and source references.
21. As a team, I want to optionally invoke map generation from CI after merges and publish the generated page separately, so that the shared map can track merged source revisions.
22. As a maintainer, I want the map's visual style and layout to remain consistent across repeated generation with the same graph, so that updates feel like the same tool and are easy to compare.

## Implementation Decisions

- The first reader is a developer who is new to the codebase; the second is a coding agent. When they need different things, the page serves the first and the query command serves the second.
- A launch view shows the nodes that one top-level launch file starts, with its includes, connected by their final names: namespaces, remappings, and parameter values are applied. Nodes of different top-level launch files are never connected to each other, because they can be alternatives. A name that these facts do not decide stays unresolved. The source view, with the names in the code, stays available.
- Test code is not read. It gives no nodes, connections, symbols, or descriptions, and the page has no control or count for it. The skill documentation states this.
- Classes with the same name in one package are separate nodes, told apart by their source file.
- The skill belongs to `ros2-core` and is invoked on demand. CI may invoke the same workflow; map generation is not tied to a workspace build.
- Each map revision is associated with one explicitly labeled ROS target environment, defaulting to the sourced environment when available.
- Static topology is the always-available baseline, derived from source, package metadata, launch descriptions, and configuration.
- Model node implementations and configured or observed node instances separately, linking an instance to its implementation when evidence supports the link.
- Render directional, selectable communication connections in the overview. Preserve shared topic, service, and action entities and endpoint roles in the underlying graph so many-to-many topic communication is not misrepresented.
- Preserve launch expressions and names that cannot be resolved statically. A runtime observation may be shown separately as evidence for the resolved name.
- Index every C++ and Python function and class in the source boundary. Each has a concise model-written description. A new map reuses the description from a supplied earlier map when the symbol's code is unchanged, so the model writes only new and changed ones.
- Represent evidence provenance on graph facts and findings. Keep extracted, observed, and inferred facts distinguishable.
- Treat incompatible publisher/subscriber QoS as an error. Treat compatible but unequal QoS settings as a warning, except queue depth, which each side chooses for itself. Default and profile values are those of ROS 2 Humble, and the map states this. QoS of services and actions is not read. Show per-endpoint settings with the source of each setting.
- Runtime snapshot mode is an explicit, read-only inspection of an already-running system. It runs on the computer that generates the map and collects graph metadata only; it does not start launch files or capture topic payloads. An observed node matches a static node instance only when their full names are equal; all others are shown as runtime-only.
- The agent reads the used parts of an external package on its hosting site, at a fixed commit, without cloning. If that is not possible, or the user wants the full package, the agent asks before it makes a temporary copy and deletes the copy after the map is made. Without consent, the package is shown as external and not read. Manifest version declarations are candidate evidence and do not silently choose a source.
- The primary artifact is one self-contained HTML page with embedded graph data. It must browse offline and be usable from static hosting. Agent questions are asked in the coding-agent session, which queries the embedded data through a command with fixed operations. Every answer includes its evidence.
- A versioned renderer owns the page's styling and interaction patterns. The agent supplies structured graph content and descriptions, not newly invented HTML/CSS. Layout is deterministic for the same graph input.
- The first version uses a consistent default style and deterministic layout. Custom themes and persistent manual layout preferences are out of scope.
- Local source links target checked-out files. CI-generated maps use links pinned to the source revision used to create the map.
- A map update compares against an earlier generated page that the user supplies; there is no history store. A renamed or moved entity is one removed and one added entity. Impact is potential, not guaranteed behavior: direct effects are shown first, and further steps only on request.
- CI invocation is optional, needs model access, and should publish the HTML separately. Generation fails with a clear message when descriptions are missing. The skill documents the command, its inputs, and its output, and contains no CI definition.

## Testing Decisions

- Test externally visible behavior at one end-to-end seam: invoke the skill against a representative fixture workspace and inspect the generated HTML and embedded graph data.
- The fixture should cover multiple packages, C++ and Python symbols, launch configuration, topic publisher/subscriber connections, service and action roles, interface definitions, remappings, and QoS evidence.
- Verify the static HTML opens without a server or network and that navigation exposes the expected topology, symbol details, evidence labels, and source links.
- Verify unresolved launch expressions remain unresolved and model-inferred facts remain distinguishable from extracted facts.
- Use a fixture runtime snapshot to verify the static/runtime overlay and discrepancy display without starting ROS nodes or capturing payloads.
- Use two source revisions to verify changed-entity and potential-impact reporting.
- Rebuilding identical graph input produces the same visual style and layout, independent of model-generated descriptions.
- There is no existing system-map implementation or test harness in this repository; the fixture-driven end-to-end seam is new and should be kept at the generated artifact boundary.

## Out of Scope

- An in-page agent chat panel or local agent bridge.
- Starting launch files or robot processes as part of runtime snapshot collection.
- Recording or displaying ROS message payloads, rosbag data, or time-series traces.
- Automatic discovery of end-to-end process traces; flows are user-requested.
- Symbol-level analysis for languages other than C++ and Python in the first version.
- Secret-suspicion scanning in the first version.
- A provider-specific CI action or hosting setup.
- User-configurable themes and saved manual node positions.

## Further Notes

- The glossary for this feature is in `CONTEXT.md` alongside this spec.
- Local issue-tracker conventions place follow-up implementation tickets in the sibling `issues/` directory.
