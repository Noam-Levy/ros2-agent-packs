# 03: Inspect services, actions, interfaces, and QoS

**What to build:** A developer can select a service or action and inspect its client/server roles and interface, or select a topic connection and inspect its message type and publisher/subscriber QoS.

**Blocked by:** 01 — Build a static ROS graph map.

**Status:** implemented

- [x] Service and action clients and servers appear as directional, selectable communication connections.
- [x] Topic, service, and action interface definitions are navigable from their connections.
- [x] Publisher and subscriber QoS settings are shown separately with evidence provenance.
- [x] Incompatible publisher/subscriber QoS pairings are reported as errors.
- [x] Compatible but unequal QoS settings, other than queue depth, are reported as warnings.
- [x] Findings are omitted or marked incomplete when available evidence cannot establish compatibility.
