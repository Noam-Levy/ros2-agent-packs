# Gazebo Sim pack

**Scope:** Gazebo Sim architecture, Entity-Component-System plugins, build,
testing, and Gazebo-specific recipes and references.

**Include:** when a project uses Gazebo Sim. Add `ros2-core` when the project
also develops ROS 2 software; the packs remain independently usable.

**Ownership boundary:** Gazebo Sim and ECS guidance only. ROS 2 integration
guidance belongs in `ros2-core` and should be linked rather than copied.

## Contents

- [gz-build](skills/gz-build/SKILL.md)
- [gz-ecs-overview](skills/gz-ecs-overview/SKILL.md)
- [gz-test](skills/gz-test/SKILL.md)
- [new-component](skills/new-component/SKILL.md)
- [new-system](skills/new-system/SKILL.md)
