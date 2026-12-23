---
name: ROS2 Node Creation
description: Design ROS 2 nodes and packages using Clean Architecture, clear module responsibilities, and maintainable file organization
---

# ROS 2 Node Creation

Use this skill to decide what a node and its surrounding modules own, where code belongs, and how to organize it as the system grows. A ROS 2 node is an infrastructure adapter: it connects ROS communication to application behavior. It should coordinate inputs and outputs, not become the home of domain policy.

For C++ projects that use the shared `common` package, follow [Common BaseNode](../common_base_node/SKILL.md) for the concrete node framework API and lifecycle. This skill explains where that node belongs in the architecture; the linked skill explains how to implement it.

## Clean Architecture in ROS 2

Keep dependencies pointed toward policy:

- **Domain** contains the system’s vocabulary, invariants, and decisions. It must not depend on ROS, transport message types, clocks, logging, or node classes.
- **Application** coordinates use cases. It depends on domain types and expresses required external capabilities through small interfaces. It should not depend on `rclcpp`, `rclpy`, or generated ROS messages.
- **Infrastructure** implements those interfaces using ROS, hardware, files, databases, or other external systems. ROS nodes, publishers, subscriptions, parameter adapters, and message conversions belong here.
- **Composition** selects implementations and connects dependencies, commonly in a bringup package, launch configuration, or executable entry point.

A typical flow is:

```text
ROS message -> node adapter -> application use case -> domain decision
                                  |
                                  +-> output port -> ROS or device adapter
```

Translate ROS messages to application/domain types at the input edge and translate results back at the output edge. Do not pass generated message types into domain logic just because they are convenient data containers. Keep ROS time and duration conversion at the infrastructure edge as well.

## Node responsibilities

A node should own ROS-facing coordination:

- create subscriptions, publishers, services, actions, timers, and diagnostics;
- decode and validate transport input that is specific to the ROS contract;
- call an application use case or an injected port;
- encode application results as ROS output;
- expose operational state through ROS logging and diagnostics.

Keep substantial business rules, state transitions, planning, and calculations in application/domain modules. A callback should make the direction of data flow clear and delegate work whose policy deserves independent tests or reuse. Avoid a “god node” that owns transport setup, domain state, algorithms, persistence, and orchestration together.

Inject dependencies at the composition edge. Application code should receive abstractions for capabilities it needs; infrastructure adapters implement those abstractions. Do not make the domain depend on a ROS interface merely to make dependency injection easier. Introduce an interface where behavior genuinely varies or needs an independent test seam, not for every class.

## Module design and SOLID

Treat a class or package as a module with an interface and implementation. Keep the interface small and put cohesive behavior behind it. A deep module gives callers useful capability without making them learn all implementation details.

Apply the principles in practical terms:

- Give each module one reason to change: node transport wiring, a use case, a domain rule, and a hardware adapter should not be one module.
- Extend behavior through focused modules and explicit policies instead of accumulating unrelated switches in a node.
- Keep substitutable implementations faithful to the same contract, including errors and timing behavior.
- Keep interfaces narrow: callers should depend only on the operations they need.
- Invert dependencies at real seams: application policy defines the required capability; infrastructure supplies the ROS/device implementation.

Prefer composition over inheritance for application behavior. Use inheritance for framework extension points only when the contract is clear. Do not build generic base classes just to avoid a few repeated lines; a shared base should own cohesive recurring behavior and provide a simpler interface than the setup it replaces.

## Organizing files and packages

Organize files by responsibility and stable change boundaries, not only by ROS entity type. A modest package might use:

```text
robot_control/
├── include/robot_control/
│   ├── application/       # use-case interfaces and orchestration
│   ├── domain/             # policy types and rules, ROS-free
│   └── infrastructure/ros/ # node and ROS adapters
├── src/
│   ├── application/
│   ├── domain/
│   ├── infrastructure/ros/
│   └── main.cpp            # composition root
├── test/
├── launch/
├── config/
├── CMakeLists.txt
└── package.xml
```

Use the smallest structure that keeps responsibilities understandable. A tiny package does not need empty folders for every layer; introduce a directory when it represents a real responsibility. Keep declarations in headers and implementations in source files where that improves compile-time isolation, reduces dependency exposure, or clarifies ownership. Avoid giant headers that pull ROS dependencies into application or domain code.

Split packages when they have a meaningful independent dependency or release boundary. A common arrangement is a ROS-free domain/application library, one or more infrastructure packages for ROS or hardware adapters, an interfaces package for generated messages when those interfaces are shared, and a bringup package for launch and composition. Do not create packages solely to mirror diagram boxes.

Keep generated ROS interfaces at the edge. If a custom message is a public contract shared by multiple packages, place it in a dedicated interfaces package. Otherwise keep transport-specific conversion close to its adapter.

## Testing by responsibility

Test domain rules as ordinary deterministic code without starting ROS. Test application use cases through their narrow ports. Test node adapters for ROS wiring, message conversion, QoS, and lifecycle behavior with ROS-aware tests. Keep hardware and external-system tests separate from fast policy tests. If testing a rule requires constructing a full node, inspect whether that rule belongs in an application/domain module instead.

## Python nodes

Apply the same dependency direction in Python. Subclass `rclpy.node.Node` in the infrastructure layer, keep ROS entity creation in the node, and delegate use cases to ROS-independent modules. Named setup methods can make initialization order clear. Avoid calling overridable setup methods from a shared base constructor.

For package scaffolding, see [New ROS 2 Package](../new_ros2_package/SKILL.md). For message transport patterns, see [ROS 2 Messaging](../ros2_messaging/SKILL.md).
