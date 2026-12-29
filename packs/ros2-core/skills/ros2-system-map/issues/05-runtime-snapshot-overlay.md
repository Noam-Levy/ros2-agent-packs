# 05: Compare static and runtime topology

**What to build:** A maintainer can inspect an already-running ROS 2 system and compare its observed graph metadata with the source-derived map, without starting nodes or recording message payloads.

**Blocked by:** 03 — Inspect services, actions, interfaces, and QoS.

**Status:** ready-for-agent

- [ ] Runtime collection is explicit and read-only and does not launch project processes.
- [ ] A snapshot records capture time and target environment along with observed names, namespaces, endpoint roles, interface types, and QoS.
- [ ] Runtime and static layers can be shown independently or overlaid in the HTML.
- [ ] Differences retain provenance and are not silently reconciled into one topology.
- [ ] No topic message payloads are captured or embedded.
