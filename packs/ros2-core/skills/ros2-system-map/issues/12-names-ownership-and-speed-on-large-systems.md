# 12: Resolve more names and owners, and stay fast, on large systems

**What to build:** On a system of about 20 packages with shared constants, helper classes, and one main launch file that starts everything, a developer sees the connections that the source proves, and gets the map in seconds.

**Blocked by:** 11 — Connect launched nodes by their final names.

**Status:** ready-for-agent

- [ ] A C++ constant that is written with namespaces or a class, such as `topics::drive::STATUS`, resolves by its qualified name, also when other scopes declare the same last name. Namespace aliases, `using` declarations and directives, nested namespace definitions, and names relative to the enclosing namespace follow the C++ rules. When two declarations fit, the name stays unresolved.
- [ ] A name that joins resolved constants and literals, such as `"~/" + std::string(topics::TIMING)`, is resolved.
- [ ] A launch file that builds its includes or nodes through a local Python function gives one entry for each call, with the values of that call: file name, arguments, keyword arguments, and conditions.
- [ ] An endpoint that a helper class creates through the node that it received belongs to that node, when the source proves that the node creates the helper and passes itself. The page shows both the node and the helper class. When several nodes create the helper, each one has the endpoint. Otherwise it stays without a known node.
- [ ] The time to make a map grows about linearly with the source. The result of each speed change is identical to the result before it.
