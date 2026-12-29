cmake_minimum_required(VERSION 3.8)
project(acme_lidar)
add_executable(lidar_node src/lidar_node.cpp)
install(TARGETS lidar_node DESTINATION lib/${PROJECT_NAME})
