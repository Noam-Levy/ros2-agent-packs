# 06: Compare map revisions and trace potential impact

**What to build:** A maintainer can compare a new map with an earlier generated page that they supply, and follow evidence-backed paths from changed source or ROS entities to potentially affected parts of the system.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS; 10 — Separate same-name nodes, leave out test code, and reuse descriptions; 11 — Connect launched nodes by their final names.

**Status:** ready-for-agent

- [ ] Each map revision records the source revision, target ROS environment, and analysis time.
- [ ] The command takes the earlier HTML page as input. No history is stored elsewhere.
- [ ] The comparison identifies changed, added, and removed packages, symbols, launch configuration, and ROS communication entities where supported.
- [ ] A renamed or moved entity is shown as one removed and one added entity.
- [ ] Direct effects of a change are shown first; further steps are shown only on request. Each path explains the graph relationships that connect it to the change.
- [ ] Impact is presented as potential reachability, not a guarantee of behavioral breakage.
- [ ] The HTML can browse the revision comparison without a server or network connection.
