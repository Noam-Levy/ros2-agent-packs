#include "camera/camera.hpp"

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<camera::Camera>(rclcpp::NodeOptions()));
  rclcpp::shutdown();
  return 0;
}
