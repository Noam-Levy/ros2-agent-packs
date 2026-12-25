# 07: Query the map and trace requested flows

**What to build:** From a coding-agent session, a maintainer can ask questions against the generated map and request a specific flow trace through ROS entities and related code, with answers linked to supporting evidence.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS.

**Status:** ready-for-agent

- [ ] The skill reads and queries the graph data embedded in the HTML artifact.
- [ ] Answers identify the map entities and source evidence that support them.
- [ ] A user-requested flow trace can cross communication connections and related implementation code.
- [ ] The skill does not present an automatically inferred end-to-end flow as confirmed behavior.
- [ ] Queries work without adding an agent bridge or backend to the static HTML page.
