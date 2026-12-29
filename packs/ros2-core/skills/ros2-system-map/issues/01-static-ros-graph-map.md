# 01: Build a static ROS graph map

**What to build:** A developer can analyze a small ROS 2 workspace and open a self-contained HTML map showing nodes and directional topic publisher/subscriber connections with source evidence.

**Blocked by:** None (can start immediately).

**Status:** implemented

- [x] The map identifies packages and the node implementations and topic endpoints it can establish from selected source.
- [x] The generated HTML opens without a server or network connection and embeds the graph data needed for browsing.
- [x] A versioned renderer applies a consistent default style and deterministic layout; model-generated text does not control HTML/CSS or layout decisions.
- [x] Rebuilding identical graph input produces the same visual style and layout.
- [x] Selecting a connection exposes its topic and endpoint details, and extracted facts link to their source evidence.
- [x] A fixture workspace with C++ and Python nodes produces the expected static graph.
