#include <rclcpp/rclcpp.hpp>

class Talker : public rclcpp::Node {
public:
  Talker() : Node("talker") {
    publisher_ = create_publisher<std_msgs::msg::String>("/chatter", 10);
  }
private:
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr publisher_;
};

class Counter : public rclcpp::Node {
public:
  Counter() : Node("counter") {
    publisher_ = create_publisher<std_msgs::msg::Int32>("/counter", 10);
  }
private:
  rclcpp::Publisher<std_msgs::msg::Int32>::SharedPtr publisher_;
};
