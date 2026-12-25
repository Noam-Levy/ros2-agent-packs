# 03: Inspect services, actions, interfaces, and QoS

**What to build:** A developer can select a service or action and inspect its client/server roles and interface, or select a topic connection and inspect its message type and publisher/subscriber QoS.

**Blocked by:** 01 — Build a static ROS graph map.

**Status:** ready-for-agent

- [ ] Service and action clients and servers appear as directional, selectable communication connections.
- [ ] Topic, service, and action interface definitions are navigable from their connections.
- [ ] Publisher and subscriber QoS settings are shown separately with evidence provenance.
- [ ] Incompatible publisher/subscriber QoS pairings are reported as errors.
- [ ] Compatible but unequal QoS settings are reported as warnings.
- [ ] Findings are omitted or marked incomplete when available evidence cannot establish compatibility.
