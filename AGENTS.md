# Agent guidance

This repository provides reusable guidance for robotics software projects.
Use the smallest set of domain packs that applies to the task. Pack guidance
is installed or referenced by the adopting project; it is not all global policy.

## Pack selection

- `packs/ros2-core/`: ROS 2 fundamentals, package and node structure,
  communication, testing, and architecture. This is the default pack.
- `packs/nav2/`: Nav2-specific architecture, plugins, configuration, and
  operational guidance. Include only for Nav2 projects; depends on ros2-core.
- `packs/ros2-control/`: ros2_control hardware, controller, and integration
  guidance. Include only when using ros2_control; depends on ros2-core.
- `packs/behaviortree/`: BehaviorTree.CPP and ROS integration guidance.
  Include only when the project uses behavior trees; depends on ros2-core.
- `packs/vda5050/`: VDA 5050 protocol and fleet integration guidance. Include
  only for VDA 5050 projects; depends on ros2-core.
- `packs/gazebo/`: Gazebo Sim and ECS plugin guidance. Include only for Gazebo
  Sim projects; ROS integration may also require ros2-core.

## Ownership and conventions

Each pack owns its domain rules, recipes, references, and examples. Keep
cross-domain ROS 2 guidance in `ros2-core`; keep domain-specific material in
its pack. Pack docs must state their scope and dependencies, and link to shared
guidance instead of copying it. Agent-platform directories such as `.claude/`
contain adapters and platform-specific workflows; they must point to pack
content rather than become a second source of domain guidance.

When adding or changing guidance, update the owning pack and its index. Keep
the root `AGENTS.md` focused on routing and repository-wide conventions.
