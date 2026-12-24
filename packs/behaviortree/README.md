# BehaviorTree pack

This directory is an installable plugin for Claude Code and Codex. Install
`ros2-core` as well when building ROS-integrated behavior trees.

**Scope:** BehaviorTree.CPP concepts, ROS integration, and behavior-tree
specific recipes and references.

**Include:** when a project uses behavior trees. **Depends on:** `ros2-core`
for shared ROS 2 conventions.

**Ownership boundary:** behavior-tree-specific guidance only. General ROS 2
practices belong in `ros2-core` and should be linked rather than copied.

## Contents

- [behaviortree_cpp](rules/behaviortree_cpp.md)
- [behaviortree_ros2](rules/behaviortree_ros2.md)
- [behaviortree_node_creation](skills/behaviortree_node_creation/SKILL.md)
