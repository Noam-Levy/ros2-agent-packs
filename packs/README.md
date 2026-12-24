# Guidance packs

Packs are the portable, domain-owned source for robotics guidance. Adopt
`ros2-core` by default, then add only the domain packs the project uses.
Each pack is also an installable plugin for Claude Code and Codex; the
marketplace catalogs at the repository root expose these directories directly.
Platform integrations (for example `.claude/`) should route agents to these
packs and provide platform-specific invocation details.

Each pack owns its rules, workflows, references, and examples. Shared ROS 2
principles belong in `ros2-core`; specialized packs depend on it instead of
duplicating those principles. Dependencies describe guidance prerequisites,
not an automatic installer or a runtime package dependency.

## Packs

| Pack | Scope | Include when | Depends on |
| --- | --- | --- | --- |
| [`ros2-core`](ros2-core/README.md) | General ROS 2 development | Building ROS 2 software | — |
| [`nav2`](nav2/README.md) | Nav2 plugins and systems | Using Nav2 | `ros2-core` |
| [`ros2-control`](ros2-control/README.md) | ros2_control hardware and controllers | Using ros2_control | `ros2-core` |
| [`behaviortree`](behaviortree/README.md) | BehaviorTree.CPP and ROS integration | Using behavior trees | `ros2-core` |
| [`vda5050`](vda5050/README.md) | VDA 5050 fleet integration | Implementing VDA 5050 | `ros2-core` |
| [`gazebo`](gazebo/README.md) | Gazebo Sim and ECS plugins | Using Gazebo Sim | —; add `ros2-core` when integrating ROS 2 |

Each directory defines its domain ownership boundary. Reusable robotics
guidance has moved into these packs; `.claude/` and other platform adapters
retain only platform-specific invocation and configuration.
