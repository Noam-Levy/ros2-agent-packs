#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/laser_scan.hpp>

namespace acme_lidar
{
class LidarNode : public rclcpp::Node
{
public:
  LidarNode() : Node("lidar")
  {
    scan_ = create_publisher<sensor_msgs::msg::LaserScan>("scan", 10);
  }

private:
  rclcpp::Publisher<sensor_msgs::msg::LaserScan>::SharedPtr scan_;
};
}  // namespace acme_lidar

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<acme_lidar::LidarNode>());
}
