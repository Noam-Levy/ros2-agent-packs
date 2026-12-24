# Nav2 pack

This directory is an installable plugin for Claude Code and Codex. Install
`ros2-core` as well to access the shared ROS 2 guidance referenced by this
pack.

**Scope:** Nav2 architecture, lifecycle and server behavior, plugin interfaces,
configuration, and Nav2-specific recipes and references.

**Include:** when a project uses Nav2. **Depends on:** `ros2-core` for shared
ROS 2 conventions.

**Ownership boundary:** Nav2-specific guidance only. General ROS 2 node,
communication, and testing practices belong in `ros2-core` and should be
linked rather than copied.

## Contents

- [nav2_architecture](rules/nav2_architecture.md)
- [nav2_msgs_reference](rules/nav2_msgs_reference.md)
- [nav2_parameters](rules/nav2_parameters.md)
- [nav2_behavior_tree](skills/nav2_behavior_tree/SKILL.md)
- [nav2_controllers](skills/nav2_controllers/SKILL.md)
- [nav2_core_interfaces](skills/nav2_core_interfaces/SKILL.md)
- [nav2_costmap](skills/nav2_costmap/SKILL.md)
- [nav2_localization](skills/nav2_localization/SKILL.md)
- [nav2_planners](skills/nav2_planners/SKILL.md)
- [nav2_servers](skills/nav2_servers/SKILL.md)
- [new_nav2_plugin](skills/new_nav2_plugin/SKILL.md)
