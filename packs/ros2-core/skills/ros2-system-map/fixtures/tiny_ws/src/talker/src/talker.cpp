#include <rclcpp/rclcpp.hpp>

class Talker : public rclcpp::Node {
public:
  Talker() : Node("talker") {
    publisher_ = create_publisher<std_msgs::msg::String>("/chatter", 10);
  }
private:
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr publisher_;
};
