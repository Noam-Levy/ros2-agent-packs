---
name: ROS2 Node Creation
description: Create ROS 2 nodes with Clean Architecture boundaries and the project common::BaseNode API for C++
---

# ROS 2 Node Creation

Keep ROS interfaces in the infrastructure layer. Put policy and business rules in application/domain code that does not depend on `rclcpp`, `rclpy`, ROS messages, or ROS services. Inject application interfaces into nodes and translate between ROS messages and application types at the node boundary.

For C++, use the project `common::BaseNode` from the `common` package. Do not create another generic base class. `BaseNode` owns setup orchestration, parameter registration, monitored subscriptions, optional diagnostics, TF context, and optional keep-alive reporting.

## C++ node lifecycle

`BaseNode::run()` calls the protected setup hooks in this order:

1. `setupParameters()`
2. `setupSubscribers()`
3. `setupPublishers()`
4. `setupServices()`
5. `setupActions()`
6. `setupOther()`
7. `setupDiagnostics()`

It then installs parameter validation and timers, calls `onStarted()`, and spins. `onStopped()` runs after spinning ends. Override only the hooks the node needs. Create entities in these hooks; do not call virtual setup methods from a constructor. Construct the node under `std::shared_ptr` and call `run()` after construction.

Use the event-driven constructor when work comes from subscriptions, services, or actions:

```cpp
ExampleNode()
    : common::BaseNode("example_node") {}
```

Use the periodic constructor when the node has a required periodic unit of work. It requires a positive rate and a non-empty callback; startup rejects an invalid callback. The timer calls the callback at the configured rate and records a work unit automatically:

```cpp
ExampleNode()
    : common::BaseNode("example_node", 20, [this] { update(); }) {}
```

Keep callbacks short and delegate substantial policy to injected application services. Periodic nodes should put periodic work in the constructor callback; event-driven nodes should do their work in subscription/service/action callbacks.

## Parameters

Declare every parameter through `parameters().declare(...)` in `setupParameters()`. Add descriptions and constraints with `common::ParamSpec`; this is the source for parameter metadata and runtime validation.

```cpp
void setupParameters() override {
  update_rate_ = parameters().declare(
      "update_rate",
      20.0,
      common::ParamSpec{}
          .withDescription("Control update frequency")
          .withUnit("Hz")
          .withRange(1.0, 100.0));

  mode_ = parameters().declare(
      "mode",
      std::string("automatic"),
      common::ParamSpec{}
          .withDescription("Operating mode")
          .withOptions({"automatic", "manual"}));
}
```

Use `.readOnly()` for values that must not change after startup. Do not separately call `declare_parameter` for parameters managed by `ParameterRegistry`.

## Publishers and QoS

Choose QoS from the communication contract. The `common/qos` header provides only the project’s named semantic profiles:

```cpp
#include "qos/qos.hpp"

// Sensor data: standard sensor profile, with caller-selected history depth.
auto sensor_qos = common::qos::SensorQoS(5);

// Retain the latest configuration sample for late joiners.
auto config_qos = common::qos::LatchedQoS(1);
```

For other policies, use standard `rclcpp::QoS` directly and make reliability, durability, and depth visible at the call site. Do not use an opaque project `DefaultQoS()` wrapper.

## Monitored subscriptions

Use `createMonitoredSubscription<MessageT>()` when the node needs to detect stale input and recovery. Provide a positive timeout, a check period if the default 50 ms does not fit, and optional transition callbacks. The timeout clock starts after the first message arrives; a topic that has never published does not transition to timed out. A later message after timeout triggers `on_recovered`.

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

The wrapper tracks message freshness; it does not count useful work. For event-driven nodes, call `markWork()` after the callback completes a useful unit of work. Avoid retaining message pointers beyond the callback unless their lifetime and executor concurrency are handled deliberately.

## Diagnostics and logging

Register diagnostics from `setupDiagnostics()` through the lazy `diagnostics()` accessor. The updater is created only when requested.

```cpp
void setupDiagnostics() override {
  diagnostics().add("node health", [this](diagnostic_updater::DiagnosticStatusWrapper& status) {
    status.summary(diagnostic_msgs::msg::DiagnosticStatus::OK, "Node is operational");
    status.add("update_rate_hz", update_rate_);
  });
}
```

Use `logger()` for structured events and fields. `BaseNode` defaults to the ROS logger adapter; inject another `common::Logger` implementation with `setLogger()` when the application uses a different observability backend. Keep logging behind the interface rather than coupling node policy to a specific backend.

## Keep-alive reporting

Keep-alive is optional and project-owned. `common::KeepAliveOptions` supplies a node ID, reporting period, and a callback receiving `common::KeepAliveRecord` (`node_id`, node name, ROS timestamp, and smoothed work rate). The base class owns timing and work-rate calculation; the project owns the message schema, topic, QoS, and transport.

Adapt records to the project’s keep-alive message and publish them from the callback. For event-driven nodes, `markWork()` contributes to the reported work rate. Periodic nodes count each periodic tick automatically. Do not count one unit twice.

```cpp
common::KeepAliveOptions keep_alive;
keep_alive.node_id = 12;
keep_alive.period = std::chrono::milliseconds(200);
keep_alive.publish = [this](const common::KeepAliveRecord& record) {
  publishProjectKeepAlive(record);  // Convert to the project's message and topic.
};
```

Pass the options to either constructor after `NodeOptions` and optional TF options. Create the publisher during `setupPublishers()`; the reporting timer starts after setup completes.

## TF context

Pass `common::TfContextOptions` to the constructor only when the node needs TF. Access the configured context through `tf()`. Keep TF message conversions and frame handling at the infrastructure boundary.

## Python nodes

`common::BaseNode` is a C++ package API. For Python, subclass `rclpy.node.Node` directly and keep setup in that concrete node’s initialization flow. Use named setup methods for parameters, subscriptions, publishers, services, and timers when that makes the order clear. Do not copy the C++ `BaseNode` abstraction into Python or call overridable setup methods from a shared base constructor.

```python
class ExampleNode(Node):
    def __init__(self):
        super().__init__("example_node")
        self._setup_parameters()
        self._setup_subscribers()
        self._setup_publishers()

    def _setup_parameters(self):
        self.declare_parameter("update_rate", 20.0)
        self.update_rate = self.get_parameter("update_rate").value
```
