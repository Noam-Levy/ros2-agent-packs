import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    lidar_dir = get_package_share_directory('acme_lidar')
    return LaunchDescription([
        DeclareLaunchArgument('teleop', default_value='teleop_twist_joy'),
        Node(package='patrol', executable='patrol'),
        Node(package='acme_lidar', executable='lidar_node', name='front_lidar'),
        Node(package='robot_state_publisher', executable='robot_state_publisher'),
        Node(package=LaunchConfiguration('teleop'), executable='teleop_node'),
        IncludeLaunchDescription(PythonLaunchDescriptionSource(
            os.path.join(lidar_dir, 'launch', 'lidar.launch.py'))),
        IncludeLaunchDescription(PythonLaunchDescriptionSource(
            os.path.join(get_package_share_directory('nav2_bringup'), 'launch', 'navigation_launch.py'))),
        IncludeLaunchDescription(PythonLaunchDescriptionSource(LaunchConfiguration('extra'))),
    ])
