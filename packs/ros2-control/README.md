# ros2_control pack

This directory is an installable plugin for Claude Code and Codex. Install
`ros2-core` as well to access the shared ROS 2 guidance referenced by this
pack.

**Scope:** ros2_control architecture, hardware interfaces, controllers, and
integration-specific recipes and references.

**Include:** when a project uses ros2_control. **Depends on:** `ros2-core` for
shared ROS 2 conventions.

**Ownership boundary:** ros2_control-specific guidance only. General ROS 2
practices belong in `ros2-core` and should be linked rather than copied.

## Contents

- [ros2_control_architecture](rules/ros2_control_architecture.md)
- [ros2_control_demos](rules/ros2_control_demos.md)
- [ros2_controllers_reference](rules/ros2_controllers_reference.md)
- [ros2_control_hardware_interface](skills/ros2_control_hardware_interface/SKILL.md)
- [ros2_controller_creation](skills/ros2_controller_creation/SKILL.md)
