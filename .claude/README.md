# Claude Code adapter

The repository root [README](../README.md) is the source of truth for installing this guidance and selecting domain packs. Start with `packs/ros2-core` for ROS 2 work, then add only the specialized packs your project uses.

This directory contains Claude Code-specific configuration: persistent context, slash commands, agents, and settings. Reusable robotics rules, workflows, and references live in the selected `packs/` directories. Copy or reference `.claude/`, the root `AGENTS.md`, and the packs your project uses so this adapter can route Claude to the shared guidance.

Claude Code loads [CLAUDE.md](CLAUDE.md) as its project context. That file points to the shared guidance and explains how the Claude-specific assets are used. For the full asset catalog, inspect the directories in this folder; catalog entries are intentionally maintained only in their owning files and pack indexes.

## Personal settings

Use `.claude/settings.local.json` for personal permissions and environment settings that should not be committed.

## Extending the adapter

Add Claude-specific commands, agents, hooks, and settings here. Put reusable robotics rules, workflows, references, and examples in the owning domain pack instead, then link to that guidance rather than duplicating it.
