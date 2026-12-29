# 11: Connect launched nodes by their final names

**What to build:** A developer can choose a launch file and see the system that it starts: each launched node with its final name, connected through the final topic, service, and action names, so that the map matches what runs.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS; 10 — Separate same-name nodes, leave out test code, and reuse descriptions.

**Status:** implemented

- [x] Each node instance has a final node name from its launch name, its namespace, and the namespaces that groups and includes push, following the ROS 2 name rules. A part that the source does not decide keeps the name unresolved, with the expression shown.
- [x] Each endpoint of an instance has a final name: relative, absolute, and private (`~/`) names are expanded, then remappings are applied by the ROS 2 rules.
- [x] An endpoint name that comes from a node parameter gets the value that the launch file or its parameter file gives, or else the default that the code declares. The page shows which one, with evidence.
- [x] A launch view exists for each launch file that has nodes, directly or through its includes, as if the file is run by itself with its own argument defaults. It includes its included files with the arguments they receive, and connects only instances of that view. QoS and interface findings apply to these connections.
- [x] Two instances of one implementation are separate boxes with their own connections.
- [x] A condition that the source does not decide does not remove a node. The node and its connections are marked as conditional.
- [x] The page switches between the source view and each launch view by mouse and keyboard. The control lists the top-level launch files first and then the files that others include, and files with the same base name are distinguishable. The page opens in the launch view when there is exactly one top-level launch file, and in the source view otherwise.
- [x] A launched node without a known implementation is shown without endpoints and with the reason.
- [x] Search, details, focus, and layout work in each view, and the output is deterministic.
