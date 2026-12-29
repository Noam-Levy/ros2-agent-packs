#include "camera/camera.hpp"
#include "sensor_msgs/msg/image.hpp"

namespace camera
{
static int clamp_rate(int value)
{
  if (value > 60) {
    return 60;
  }
  return value;
}

Camera::Camera(const rclcpp::NodeOptions & options)
: Node("camera", options), rate_{clamp_rate(30)}
{
  publisher_ = create_publisher<sensor_msgs::msg::Image>("image", 10);
  capture();
}

void Camera::capture()
{
  RCLCPP_INFO(get_logger(), "rate %d", rate());
}
}  // namespace camera

RCLCPP_COMPONENTS_REGISTER_NODE(camera::Camera)
