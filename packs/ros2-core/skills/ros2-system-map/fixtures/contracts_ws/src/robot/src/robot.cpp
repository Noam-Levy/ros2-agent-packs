#include <rclcpp/rclcpp.hpp>
#include <rclcpp_action/rclcpp_action.hpp>

class Robot : public rclcpp::Node {
public:
  using Dock = robot_msgs::action::Dock;

  explicit Robot(const rclcpp::QoS & log_qos) : Node("robot") {
    battery_ = create_publisher<robot_msgs::msg::Battery>("/battery", rclcpp::SensorDataQoS());
    state_ = create_publisher<std_msgs::msg::String>("/state", rclcpp::QoS(1).transient_local());
    log_ = create_publisher<std_msgs::msg::String>("/log", log_qos);
    mode_ = create_publisher<std_msgs::msg::String>("/mode", 10);
    reset_ = create_service<robot_msgs::srv::Reset>("/reset", on_reset);
    dock_ = rclcpp_action::create_server<Dock>(this, "/dock", on_goal, on_cancel, on_accepted);
  }
};
