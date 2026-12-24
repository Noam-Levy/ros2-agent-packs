# ROS 2 and robotics agent guidance

This repository provides reusable instructions for AI coding agents working on robotics software. The guidance is organized into portable domain packs, with small platform-specific adapters for tools such as Claude Code and Codex.

## Choose packs

Start with [`packs/ros2-core`](packs/ros2-core/README.md) for ROS 2 projects. Add only the packs your project uses:

| Pack | Use it for | Requires |
| --- | --- | --- |
| [`ros2-core`](packs/ros2-core/README.md) | General ROS 2 development | — |
| [`nav2`](packs/nav2/README.md) | Nav2 systems and plugins | `ros2-core` |
| [`ros2-control`](packs/ros2-control/README.md) | Hardware interfaces and controllers | `ros2-core` |
| [`behaviortree`](packs/behaviortree/README.md) | BehaviorTree.CPP and ROS integration | `ros2-core` |
| [`vda5050`](packs/vda5050/README.md) | VDA 5050 fleet integration | `ros2-core` |
| [`gazebo`](packs/gazebo/README.md) | Gazebo Sim and ECS plugins | —; add `ros2-core` for ROS integration |

Pack dependencies describe which guidance to include together. They are not software dependencies or an automatic installer. See the [pack index](packs/README.md) for scope and ownership details.

## Install in a project

Copy or reference the root `AGENTS.md` and the selected `packs/` directories from this repository in your project. Keep the relative layout so the links and routing instructions work. For a ROS 2 project, begin with `AGENTS.md` and `packs/ros2-core/`; add specialized packs as needed.

To use Claude Code, also copy or reference `.claude/`. For Codex, use `.agents/skills/ros2-pack-router/` and the notes in `.codex/`. These directories provide platform-specific routing and invocation; the packs remain the source for domain guidance.

```text
your-project/
├── AGENTS.md
├── packs/
│   └── ros2-core/
├── .claude/                 # optional Claude Code adapter
├── .agents/skills/          # optional Codex skill adapter
└── .codex/                  # optional Codex notes
```

The root [`AGENTS.md`](AGENTS.md) explains how agents select and apply guidance. Platform-specific setup is documented in [`.claude/README.md`](.claude/README.md) and [`.codex/README.md`](.codex/README.md).

## Install packs from a marketplace

Each directory under `packs/` is a plugin for Claude Code and Codex. Install
only the packs you use. Specialized ROS 2 packs refer to shared guidance in
`ros2-core`, so install that pack alongside them.

For Claude Code, add this repository as a marketplace and install a pack:

```sh
claude plugin marketplace add Noam-Levy/ros2-claude-code-template
claude plugin install ros2-core@ros2-agent-packs
```

For Codex, add the repository marketplace:

```sh
codex plugin marketplace add Noam-Levy/ros2-claude-code-template
```

Then choose and install the desired pack in the Codex Plugins Directory. The
catalogs are `.claude-plugin/marketplace.json` and
`.agents/plugins/marketplace.json`; both point to the same pack directories.
The plugins install skills and their pack references. To use this repository's
root `AGENTS.md` as project guidance, keep or copy it into the target project.

## Contributing

Put domain rules, workflows, examples, and references in their owning pack. Keep platform directories focused on adapter behavior and link to pack content instead of copying it. Update the pack index when adding or changing a pack.

## Attribution

This template is maintained by [Noam Levy](https://github.com/Noam-Levy) in
the [ros2-claude-code-template repository](https://github.com/Noam-Levy/ros2-claude-code-template).
Pack guidance draws on the upstream ROS 2, Nav2, ros2_control,
BehaviorTree.CPP, VDA 5050, and Gazebo projects; relevant source locations
and documentation are cited in the owning pack files.

## License

This project is available under the Apache 2.0 License.
