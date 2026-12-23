---
name: ros2-pack-router
description: Select and apply this repository's portable ROS 2 and robotics guidance packs when planning, implementing, reviewing, or testing robotics software.
---

# Route work to guidance packs

1. Read the repository root `AGENTS.md` and `packs/README.md`.
2. Select the smallest set of packs that covers the task. `ros2-core` is the
   default for ROS 2 work. Add `nav2`, `ros2-control`, `behaviortree`, or
   `vda5050` only when the task uses that domain. Use `gazebo` for Gazebo Sim
   work, adding `ros2-core` when ROS integration is involved.
3. Read the selected pack's README and the specific guidance files it points
   to. Treat pack content as the source of domain rules and procedures; do not
   infer details from an index when the owning guidance is available.
4. Follow the applicable instructions and report which pack guidance informed
   the work when that context helps explain a design or review decision.

Do not duplicate domain guidance in this skill. Keep Codex-specific project
settings in `.codex/config.toml` only when the adopting project deliberately
chooses them.
