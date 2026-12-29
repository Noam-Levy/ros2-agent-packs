# 07: Query the map and trace requested flows

**What to build:** From a coding-agent session, a maintainer can ask questions against the generated map and request a specific flow trace through ROS entities and related code, with answers linked to supporting evidence.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS; 10 — Separate same-name nodes, leave out test code, and reuse descriptions; 11 — Connect launched nodes by their final names.

**Status:** ready-for-agent

- [ ] A query command reads the graph data embedded in the HTML artifact and offers a small set of fixed operations, such as showing a node, listing the users of a topic, and finding a path between two entities.
- [ ] Every answer identifies the map entities and source evidence that support it, and stays small enough for an agent's context on a large map.
- [ ] A user-requested flow trace can cross communication connections and related implementation code.
- [ ] The skill does not present an automatically inferred end-to-end flow as confirmed behavior.
- [ ] Queries work without adding an agent bridge or backend to the static HTML page.
