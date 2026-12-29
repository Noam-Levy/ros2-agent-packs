from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, GroupAction, IncludeLaunchDescription
from launch.conditions import IfCondition, UnlessCondition
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node, PushRosNamespace, SetRemap
from launch_ros.substitutions import FindPackageShare
def generate_launch_description():
    share = FindPackageShare('bot')
    return LaunchDescription([
        DeclareLaunchArgument('ns', default_value='r1'),
        DeclareLaunchArgument('sim', default_value='false'),
        Node(package='bot', executable='drive', namespace=LaunchConfiguration('ns'), remappings=[('cmd', '/r1/cmd_vel')], parameters=[{'out_topic': 'odom'}]),
        Node(package='bot', executable='plan', name='planner', namespace=LaunchConfiguration('ns')),
        GroupAction([PushRosNamespace('fleet'), SetRemap('/diag', '/fleet_diag'),
            Node(package='bot', executable='drive', name='base', namespace='r2', remappings=[('~/state', 'st')], parameters=[PathJoinSubstitution([share, 'config', 'p.yaml'])]),
            Node(package='bot', executable='drive', name='abs', namespace='/abs', parameters=[PathJoinSubstitution([share, 'config', 'p.yaml'])]),
            IncludeLaunchDescription(PathJoinSubstitution([share, 'launch', 'sub.launch.xml']), launch_arguments={'who': 'sub_plan'}.items())]),
        Node(package='bot', executable='plan', name='sim_plan', condition=IfCondition(LaunchConfiguration('sim'))),
        Node(package='bot', executable='plan', name='real_plan', condition=UnlessCondition(LaunchConfiguration('sim'))),
    ])
