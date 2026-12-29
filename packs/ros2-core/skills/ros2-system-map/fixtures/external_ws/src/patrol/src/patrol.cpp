#include "geometry_msgs/msg/twist.hpp"
#include "rclcpp/rclcpp.hpp"
#include "sensor_msgs/msg/laser_scan.hpp"
#include "std_srvs/srv/trigger.hpp"

class Patrol : public rclcpp::Node
{
public:
  Patrol() : Node("patrol")
  {
    drive_ = create_publisher<geometry_msgs::msg::Twist>("cmd_vel", 10);
    scan_ = create_subscription<sensor_msgs::msg::LaserScan>(
      "scan", 10, [](sensor_msgs::msg::LaserScan::SharedPtr) {});
  }

private:
  rclcpp::Publisher<geometry_msgs::msg::Twist>::SharedPtr drive_;
  rclcpp::Subscription<sensor_msgs::msg::LaserScan>::SharedPtr scan_;
};

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<Patrol>());
}
