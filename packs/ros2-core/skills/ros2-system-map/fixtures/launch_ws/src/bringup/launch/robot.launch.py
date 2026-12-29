import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, GroupAction, IncludeLaunchDescription
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import LoadComposableNodes, Node, PushRosNamespace
from launch_ros.descriptions import ComposableNode


def generate_launch_description():
    camera_dir = get_package_share_directory('camera')
    robot = LaunchConfiguration('robot')
    params = LaunchConfiguration('params')
    remappings = [('/tf', 'tf')]

    viewer = Node(
        package='viewer',
        executable='viewer',
        name=[robot, '_viewer'],
        remappings=remappings + [('image_raw', 'image')],
        parameters=[params, {'scale': 2, 'robot': robot}],
    )
    group = GroupAction(
        condition=IfCondition(LaunchConfiguration('enabled')),
        actions=[
            PushRosNamespace(robot),
            viewer,
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(os.path.join(camera_dir, 'launch', 'camera.launch.xml')),
                launch_arguments={'device': '/dev/video1', 'side': robot}.items(),
            ),
        ],
    )
    composed = LoadComposableNodes(
        target_container='box',
        composable_node_descriptions=[
            ComposableNode(package='camera', plugin='camera::Camera', name='late_camera'),
            ComposableNode(package='camera', plugin='camera::Missing'),
        ],
    )

    ld = LaunchDescription()
    ld.add_action(DeclareLaunchArgument('robot', default_value='r1'))
    ld.add_action(DeclareLaunchArgument(
        'params', default_value=os.path.join(camera_dir, 'config', 'camera.yaml')))
    ld.add_action(group)
    ld.add_action(composed)
    return ld
