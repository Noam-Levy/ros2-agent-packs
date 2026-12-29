import rclpy
from rclpy.node import Node
from std_msgs.msg import String
from std_srvs.srv import Trigger
class Drive(Node):
    def __init__(self):
        super().__init__('drive')
        self.declare_parameter('out_topic', 'odom')
        self.create_subscription(String, 'cmd', self.cb, 10)
        self.create_publisher(String, self.get_parameter('out_topic').value, 10)
        self.create_publisher(String, '~/state', 10)
        self.create_publisher(String, '/diag', 10)
        self.create_service(Trigger, 'reset', self.cb)
    def cb(self, *a): pass
def main():
    rclpy.init(); rclpy.spin(Drive())
