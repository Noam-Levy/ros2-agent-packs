# 05: Compare static and runtime topology

**What to build:** A maintainer can inspect an already-running ROS 2 system and compare its observed graph metadata with the source-derived map, without starting nodes or recording message payloads.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS; 10 — Separate same-name nodes, leave out test code, and reuse descriptions; 11 — Connect launched nodes by their final names.

**Status:** ready-for-agent

- [ ] Runtime collection is explicit and read-only, runs on the computer that generates the map, and does not launch project processes.
- [ ] A snapshot records capture time and target environment along with observed names, namespaces, endpoint roles, interface types, and QoS.
- [ ] Runtime and static layers can be shown independently or overlaid in the HTML.
- [ ] An observed node matches a static node instance only when their full names are equal. All other observed nodes are in a separate runtime-only group.
- [ ] Differences retain provenance and are not silently reconciled into one topology.
- [ ] No topic message payloads are captured or embedded.
