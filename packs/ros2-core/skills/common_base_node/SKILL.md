---
name: Common BaseNode
description: Apply the project BaseNode structure and lifecycle concepts to ROS 2 nodes in any supported language; use the concrete common::BaseNode API for C++ only
---

# Common BaseNode

Use this skill when implementing ROS 2 nodes in any supported language. It describes the project's shared node structure and lifecycle conventions: declare setup responsibilities in distinct hooks, keep configuration ordered and separate from runtime behavior, distinguish event-driven work from periodic work, and keep shared mechanics out of application policy.

The concrete implementation is the C++ `common::BaseNode` API in the `common` package. Use that API only for C++ nodes in workspaces that provide the package. For Python or another supported language, translate the structural and lifecycle guidance into that language's ROS 2 framework and existing project conventions. Do not invent or imply a Python `BaseNode`, `ParamSpec`, logger, monitoring, or other API supplied by the C++ package. Do not create a parallel generic base class unless the project explicitly calls for one.

For architecture, responsibilities, module boundaries, and file/package organization, see [ROS 2 Node Creation](../ros2_node_creation/SKILL.md).

## Shared structure and lifecycle concepts

For every language, keep node setup responsibilities explicit and ordered: parameters, subscriptions, publishers, services, actions, other resources, and diagnostics where supported. Configure resources after the concrete node is constructed; avoid virtual or overridable setup calls from a base constructor. Separate event-triggered work from required periodic work, and make the periodic callback explicit when the node requires periodic execution. Preserve the same startup validation and runtime behavior across node styles.

Map these conventions to the target language's native ROS 2 facilities. For example, a Python node can use clearly named private setup methods called in order from its concrete initialization flow, while keeping callbacks and application policy in their appropriate modules. Reuse established project abstractions where they exist; this skill does not define a Python API for the C++ `common` package.

## C++ `common::BaseNode` implementation

All API names and code examples in the sections below are specific to the
project's C++ `common::BaseNode` implementation. For other languages, apply
the shared concepts above using the target language's native ROS 2 APIs; these
examples do not imply equivalent Python or cross-language APIs.

Construct the node under `std::shared_ptr`, then call `run()` after construction. `run()` calls the protected hooks in this order:

1. `setupParameters()`
2. `setupSubscribers()`
3. `setupPublishers()`
4. `setupServices()`
5. `setupActions()`
6. `setupOther()`
7. `setupDiagnostics()`

It then installs parameter validation and timers, calls `onStarted()`, and spins. `onStopped()` runs after spinning ends. Override only needed hooks. Framework calls happen after construction; avoid calling virtual setup methods from constructors.

Use the event-driven constructor when work is triggered by subscriptions, services, or actions:

```cpp
class StateNode final : public common::BaseNode {
public:
  StateNode() : BaseNode("state_node") {}

protected:
  void setupSubscribers() override;
  void setupPublishers() override;
};
```

Use the periodic constructor when the node has required periodic work. It takes a positive rate and a non-empty callback; startup rejects an invalid callback. Each timer tick calls the callback and automatically records one work unit:

```cpp
StateNode() : BaseNode("state_node", 20, [this] { update(); }) {}
```

Put periodic work in that callback and event-driven work in the relevant ROS callback. Keep those callbacks focused and delegate substantial policy to application modules.

## Parameters

Declare node parameters through `parameters().declare(...)` in `setupParameters()`. `common::ParamSpec` carries descriptions, units, groups, ranges, options, and read-only policy; this registry is also the source for runtime validation.

```cpp
void setupParameters() override {
  update_rate_ = parameters().declare(
      "update_rate", 20.0,
      common::ParamSpec{}
          .withDescription("Control update frequency")
          .withUnit("Hz")
          .withRange(1.0, 100.0));
}
```

Do not separately call `declare_parameter` for parameters managed by `ParameterRegistry`. Use `.readOnly()` for values that cannot change after startup.

## Subscriptions and freshness monitoring

Use `createMonitoredSubscription<MessageT>()` when stale input and recovery must be detected. Supply a positive timeout; the check period defaults to 50 ms. The timeout clock begins with the first received message, so a topic that has never published does not transition to timed out. A message after a timeout causes the recovery callback when the watchdog next checks freshness.

```cpp
void setupSubscribers() override {
  common::FreshnessPolicy freshness;
  freshness.timeout = std::chrono::seconds(2);
  freshness.on_timeout = [this] { logger().warn("input_stale"); };
  freshness.on_recovered = [this] { logger().info("input_recovered"); };

  input_ = createMonitoredSubscription<std_msgs::msg::String>(
      "input", common::qos::SensorQoS(5),
      [this](std_msgs::msg::String::ConstSharedPtr message) {
        handleInput(message->data);
        markWork();
      },
      std::move(freshness));
}
```

Monitoring tracks arrival freshness, not useful work. Event-driven callbacks call `markWork()` after completing a useful unit. Avoid retaining message pointers beyond the callback unless their lifetime and executor concurrency are intentionally managed.

## QoS

Choose QoS from the communication contract. Include `qos/qos.hpp` for project semantic helpers:

```cpp
auto sensor_qos = common::qos::SensorQoS(5);
auto best_effort_qos = common::qos::BestEffortQoS(10);
auto reliable_qos = common::qos::ReliableQoS(10);
auto latched_qos = common::qos::LatchedQoS(1);
```

Each helper accepts a history depth. `SensorQoS` uses the sensor data profile; `BestEffortQoS` and `ReliableQoS` select the reliability policy with volatile durability; `LatchedQoS` selects reliable transient-local durability. For other profiles, use standard `rclcpp` QoS APIs directly so policy and depth are visible at the call site. There is no `DefaultQoS()` wrapper.

## Diagnostics

Register diagnostics in `setupDiagnostics()` through the lazy `diagnostics()` accessor. The updater is created only when requested:

```cpp
void setupDiagnostics() override {
  diagnostics().add("node health", [this](diagnostic_updater::DiagnosticStatusWrapper& status) {
    status.summary(diagnostic_msgs::msg::DiagnosticStatus::OK, "Node is operational");
    status.add("update_rate_hz", update_rate_);
  });
}
```

Report externally meaningful state, thresholds, and actionable descriptions. Keep policy calculations in application/domain modules; use the updater callback to expose their current result.

## Logging

Use `logger()` for structured events and fields. The default adapter uses the ROS logger. Call `setLogger()` with another `common::Logger` implementation when the application routes observability elsewhere. Keep the logging interface at the node seam instead of coupling application policy to a backend.

## TF context

Pass `common::TfContextOptions` to the constructor only when the node needs TF. Access the configured context with `tf()`. Keep TF lookup, frame IDs, and message conversion in infrastructure code; pass application-friendly values into policy modules.

## Keep-alive

Keep-alive is optional and project-owned. `common::KeepAliveOptions` supplies a node ID, reporting period, and callback receiving a `common::KeepAliveRecord` with node ID, node name, ROS timestamp, and smoothed work rate. BaseNode owns timing and rate calculation; the project owns message schema, topic, QoS, and transport.

Create the publisher in `setupPublishers()` and adapt the record in the callback:

```cpp
common::KeepAliveOptions keep_alive;
keep_alive.node_id = 12;
keep_alive.period = std::chrono::milliseconds(200);
keep_alive.publish = [this](const common::KeepAliveRecord& record) {
  publishProjectKeepAlive(record);
};
```

Pass options after `NodeOptions` and optional TF options in either constructor. The reporting timer starts after setup completes. Event-driven nodes call `markWork()` after a useful unit completes; periodic nodes count each tick automatically. Do not count a unit twice.
