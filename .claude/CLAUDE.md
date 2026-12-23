# Claude adapter

Follow the repository guidance in [`../AGENTS.md`](../AGENTS.md). Select the
smallest relevant set of guidance packs from [`../packs/README.md`](../packs/README.md)
and follow the selected pack instructions for domain work.

This file contains Claude-specific routing only. Skills, rules, recipes, and
reference material belong to the shared packs. Use Claude commands and agents
when their platform-specific workflow is useful; their definitions live under
`.claude/commands/` and `.claude/agents/`.

For Claude settings and hooks, see [`settings.json`](settings.json). Keep
personal permission and environment overrides in the untracked
`.claude/settings.local.json`.
