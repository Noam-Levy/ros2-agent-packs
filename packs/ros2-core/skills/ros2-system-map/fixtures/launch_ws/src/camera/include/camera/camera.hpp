#pragma once
#include "rclcpp/rclcpp.hpp"

namespace camera
{
class Camera : public rclcpp::Node
{
public:
  explicit Camera(const rclcpp::NodeOptions & options);
  int rate() const { return rate_; }

private:
  void capture();
  int rate_{10};
};
}  // namespace camera
