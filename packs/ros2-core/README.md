# ROS 2 core pack

**Scope:** portable guidance shared by ROS 2 projects, including architecture,
packages, nodes, communication, launch, transforms, diagnostics, and testing.

**Include:** by default for ROS 2 projects. Specialized ROS 2 packs depend on
this pack and should link here for shared conventions rather than copy them.

**Ownership boundary:** general ROS 2 rules, recipes, references, and examples.
Nav2, ros2_control, BehaviorTree.CPP, and VDA 5050 specifics belong in their
own packs. Agent-specific commands and configuration belong in platform
adapters.
