cmake_minimum_required(VERSION 3.8)
project(camera)

set(executable_name camera_node)
add_library(${PROJECT_NAME}_component SHARED src/camera.cpp)
rclcpp_components_register_nodes(${PROJECT_NAME}_component "camera::Camera")

add_executable(${executable_name}
  src/main.cpp  # constructs the node
)

function(tool name)
  add_executable(${name} src/${name}.cpp)
endfunction()
tool(calibrate)
