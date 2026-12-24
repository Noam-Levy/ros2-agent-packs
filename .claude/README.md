# Optional Claude Code adapter

The repository root [README](../README.md) is the source of truth for installing the platform-neutral `AGENTS.md` guidance and selecting domain packs. Start with `packs/ros2-core` for ROS 2 work, then add only the specialized packs the project uses.

This directory contains optional Claude Code commands, agents, skills, hooks, and settings. Use it only when a project uses Claude Code; other agents can use their own adapters. Reusable robotics rules, workflows, references, and examples belong in `packs/`.

The Claude Code marketplace distributes the domain packs as plugins. It does
not currently package these repository-local commands, agents, or settings;
copy this adapter into a project when those workflows are needed.

## Personal settings

Use `.claude/settings.local.json` for personal permissions and environment settings that should not be committed.

## Extending the adapter

Add Claude-specific commands, agents, hooks, and settings here. Put reusable robotics guidance in its owning domain pack and link to it instead of duplicating it.
