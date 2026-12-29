# 10: Separate same-name nodes, leave out test code, and reuse descriptions

**What to build:** A developer sees only the real system in the map, with one node for each node implementation, and can generate the map again without writing every description again.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS.

**Status:** ready-for-agent

- [ ] Classes with the same name in different files of one package are separate nodes with stable identities, and each keeps only its own endpoints.
- [ ] The page tells such nodes apart by their source file.
- [ ] A class declared in a header and implemented in another file of the package is still one node.
- [ ] Test directories, test files, and packages made for tests are not read. They give no nodes, connections, symbols, launch instances, or descriptions.
- [ ] The page has no control or count for test code. The skill documentation states that test code is not included and how it is recognized.
- [ ] A source root that the user selects explicitly is read even when its own path looks like test code.
- [ ] Given an earlier generated page, the command reuses the description of every symbol whose code is unchanged and lists only new and changed symbols for the agent to describe.
- [ ] A reused description keeps its model-inferred provenance, and a changed symbol never keeps its old description.
