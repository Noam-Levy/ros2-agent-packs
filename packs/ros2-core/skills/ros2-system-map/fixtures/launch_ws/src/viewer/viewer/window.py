from rclpy.node import Node
from sensor_msgs.msg import Image


class Window(Node):
    def __init__(self):
        super().__init__('window')
        self.create_subscription(Image, 'image_raw', self.show, 10)

    def show(self, message):
        self.scale(message)

    def scale(self, message):
        return message
