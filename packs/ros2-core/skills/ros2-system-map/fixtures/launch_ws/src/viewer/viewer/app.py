import rclpy

from viewer.window import Window


def main():
    rclpy.init()
    rclpy.spin(Window())
