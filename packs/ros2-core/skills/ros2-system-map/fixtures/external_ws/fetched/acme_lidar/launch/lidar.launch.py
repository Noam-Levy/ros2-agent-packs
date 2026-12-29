from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    return LaunchDescription([Node(package='acme_lidar', executable='lidar_node', name='lidar')])
