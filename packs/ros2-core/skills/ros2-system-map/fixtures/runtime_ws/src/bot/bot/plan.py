import rclpy
from rclpy.node import Node
from std_msgs.msg import String
from std_srvs.srv import Trigger
class Plan(Node):
    def __init__(self):
        super().__init__('plan')
        self.create_publisher(String, 'cmd_vel', 10)
        self.create_subscription(String, 'odom', self.cb, 10)
        self.create_client(Trigger, 'reset')
    def cb(self, *a): pass
def main():
    rclpy.init(); rclpy.spin(Plan())
