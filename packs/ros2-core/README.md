# ROS 2 core pack

This directory is an installable plugin for Claude Code and Codex. Its
`skills/` and `rules/` are packaged together so guidance remains available
after installation from the plugin cache.

**Scope:** portable guidance shared by ROS 2 projects, including architecture,
packages, nodes, communication, launch, transforms, diagnostics, and testing.

**Include:** by default for ROS 2 projects. Specialized ROS 2 packs depend on
this pack and should link here for shared conventions rather than copy them.

**Ownership boundary:** general ROS 2 rules, recipes, references, and examples.
Nav2, ros2_control, BehaviorTree.CPP, and VDA 5050 specifics belong in their
own packs. Agent-specific commands and configuration belong in platform
adapters.

## Contents

- [clean_architecture](rules/clean_architecture.md)
- [robot_specific](rules/robot_specific.md)
- [ros2_communication](rules/ros2_communication.md)
- [ros2_general](rules/ros2_general.md)
- [ros2_nodes](rules/ros2_nodes.md)
- [testing](rules/testing.md)
- [new_ros2_package](skills/new_ros2_package/SKILL.md)
- [new_ros2_workspace](skills/new_ros2_workspace/SKILL.md)
- [ros2_bag](skills/ros2_bag/SKILL.md)
- [ros2_diagnostics](skills/ros2_diagnostics/SKILL.md)
- [ros2_launch_config](skills/ros2_launch_config/SKILL.md)
- [ros2_lifecycle](skills/ros2_lifecycle/SKILL.md)
- [ros2_messaging](skills/ros2_messaging/SKILL.md)
- [ros2_node_creation](skills/ros2_node_creation/SKILL.md)
- [common_base_node](skills/common_base_node/SKILL.md)
- [ros2_service_action](skills/ros2_service_action/SKILL.md)
- [ros2-system-map](skills/ros2-system-map/SKILL.md)
- [ros2_testing](skills/ros2_testing/SKILL.md)
- [ros2_transforms](skills/ros2_transforms/SKILL.md)
