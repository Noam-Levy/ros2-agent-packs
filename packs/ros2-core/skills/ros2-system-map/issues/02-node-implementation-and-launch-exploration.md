# 02: Explore node implementations and launch configuration

**What to build:** A developer can focus on a node and navigate from its configured launch instances and configuration to its C++ or Python implementation, functions, classes, relationships, and concise descriptions.

**Blocked by:** 01 — Build a static ROS graph map.

**Status:** implemented

- [x] Node implementations are distinguished from configured launch instances and linked when source evidence supports the relationship.
- [x] Launch files, includes, namespaces, remappings, and parameter configuration are related to the affected node instances.
- [x] Every C++ and Python function and class in the selected source boundary is indexed with source location and code relationships.
- [x] Every indexed function and class receives a concise model-generated description in the map.
- [x] Names or substitutions that cannot be resolved statically remain explicitly unresolved and link to their source.

The script indexes symbols and embeds descriptions; the agent that runs the skill writes them (see "Describe the symbols" in `SKILL.md`). The page and the command report every symbol that has no description. The index leaves out C++ functions that have no body in the source and are not pure virtual, lambdas, and code that a macro generates.
