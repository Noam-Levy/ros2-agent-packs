# VDA 5050 pack

This directory is an installable plugin for Claude Code and Codex. Install
`ros2-core` as well to access the shared ROS 2 guidance referenced by this
pack.

**Scope:** VDA 5050 protocol, message semantics, and fleet integration
guidance, recipes, and references.

**Include:** when implementing a VDA 5050 interface. **Depends on:**
`ros2-core` for shared ROS 2 conventions when the integration uses ROS 2.

**Ownership boundary:** protocol and integration-specific guidance only.
General ROS 2 practices belong in `ros2-core` and should be linked rather
than copied.

## Contents

- [vda5050_implementation_formats](rules/vda5050_implementation_formats.md)
- [vda5050_messages](rules/vda5050_messages.md)
- [vda5050_protocol](rules/vda5050_protocol.md)
- [vda5050_integration](skills/vda5050_integration/SKILL.md)
