# Codex integration

Codex reads the repository's root [`AGENTS.md`](../AGENTS.md) as project
guidance. That file routes work to the portable domain packs in
[`packs/README.md`](../packs/README.md); use only the packs relevant to the
task.

Repo-local Codex skills use the standard `.agents/skills/<skill>/SKILL.md`
location. The [`ros2-pack-router`](../.agents/skills/ros2-pack-router/SKILL.md)
skill helps select and load the appropriate pack guidance.

This directory is reserved for optional Codex project configuration in
`.codex/config.toml`. The template does not set model, approval, sandbox, or
tool permissions for adopting projects.

The repo marketplace at [`.agents/plugins/marketplace.json`](../.agents/plugins/marketplace.json)
distributes the domain packs as Codex plugins. Install `ros2-core` first for
general ROS 2 work, then add any domain plugins the project uses.

Codex's marketplace catalog identifies the marketplace by name and display
name. Pack descriptions are in their `plugin.json` manifests. Upstream fork
attribution is documented in the root README.
