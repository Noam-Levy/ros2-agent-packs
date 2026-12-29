from rclpy.action import ActionClient
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from robot_msgs.action import Dock
from robot_msgs.msg import Battery
from robot_msgs.srv import Reset
from std_msgs.msg import Bool, String

RELIABLE = QoSProfile(depth=5, reliability=ReliabilityPolicy.RELIABLE)


class Operator(Node):
    def __init__(self):
        super().__init__('operator')
        self.create_subscription(Battery, '/battery', self.on_battery, RELIABLE)
        self.create_subscription(String, '/state', self.on_state, 1)
        self.create_subscription(String, '/log', self.on_log, 10)
        self.create_subscription(Bool, '/mode', self.on_mode, 10)
        self.reset = self.create_client(Reset, '/reset')
        self.dock = ActionClient(self, Dock, '/dock')
