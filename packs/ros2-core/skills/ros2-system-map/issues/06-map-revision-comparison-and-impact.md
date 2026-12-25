# 06: Compare map revisions and trace potential impact

**What to build:** A maintainer can compare a new map with the last available revision and follow evidence-backed paths from changed source or ROS entities to potentially affected parts of the system.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS.

**Status:** ready-for-agent

- [ ] Each map revision records the source revision, target ROS environment, and analysis time.
- [ ] The comparison identifies changed, added, and removed packages, symbols, launch configuration, and ROS communication entities where supported.
- [ ] Potential impact paths explain the graph relationships that connect a change to each affected item.
- [ ] Impact is presented as potential reachability, not a guarantee of behavioral breakage.
- [ ] The HTML can browse the revision comparison without a server or network connection.
