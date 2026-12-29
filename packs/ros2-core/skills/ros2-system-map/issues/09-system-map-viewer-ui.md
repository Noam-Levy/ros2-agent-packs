# 09: Build a polished interactive system-map viewer

**What to build:** A developer can explore the generated ROS graph in a clear, polished viewer with the visual quality and ease of navigation of modern codebase maps, while keeping ROS-specific graph semantics and evidence visible.

**Reference:** [Floorplan live demo](https://haydenschmitty.github.io/floorplan-demo/). Use it as a reference for clarity, navigation, and interaction quality; do not copy its visual design.

**Blocked by:** 01 — Build a static ROS graph map.

**Status:** ready-for-agent

- [ ] The viewer presents a navigable graph canvas with readable node and connection styling, a clear visual hierarchy, and a legend for ROS graph roles.
- [ ] Users can pan and zoom the graph, return to a fit-to-view state, and focus the canvas on a selected node or connection.
- [ ] Users can search nodes, packages, and topics; matching graph entities are highlighted and can be selected.
- [ ] Selecting a node or connection opens a details panel with its ROS role, package or endpoint information, and source evidence.
- [ ] Keyboard users can reach and select graph entities, operate viewer controls, and see focus clearly.
- [ ] The layout and controls remain usable on narrow screens and with larger graphs.
- [ ] The viewer remains one self-contained offline HTML artifact with no external scripts, stylesheets, fonts, or network requests.
- [ ] Renderer-owned presentation remains deterministic for identical graph input and independent of model-generated descriptions.
- [ ] Fixture-based checks cover the visible canvas structure, focus and selection behavior, search, and deterministic output.

**Out of scope:** Changes to static source extraction, launch/configuration analysis, runtime snapshots, graph revision comparison, agent query behavior, or CI integration. Those remain in their existing tickets.
