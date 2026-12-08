# SPDX-License-Identifier: MIT
# Runs INSIDE the vendor container (ex001-robot_client-1) under its ROS 2 Python; never imported by
# vla_maas_robot. From dream-quanta-x1-pro/src/ros_feedback.py.
"""Container-side, subscription-only ROS worker. stdin EOF ends the worker.

Streams /<side>_arm and /<side>_gripper joint_states as JSON lines on stdout.
"""
import json
import sys
import threading
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import JointState


def main():
    rclpy.init()
    node = Node("dream_quanta_read_only_feedback")
    stopping = threading.Event()
    last = {}
    subscriptions = []

    def receive(topic, message):
        now = time.monotonic()
        stamp=message.header.stamp.sec + message.header.stamp.nanosec / 1e9
        # Do not let a queued old packet consume this topic's throttle slot.
        if not -.1 <= time.time()-stamp < .15:
            return
        if now - last.get(topic, 0) < .02:
            return
        last[topic] = now
        print(json.dumps(dict(topic=topic, stamp=stamp,
            names=list(message.name), positions=list(message.position),
            velocities=list(message.velocity), efforts=list(message.effort))), flush=True)

    for side in ("left", "right"):
        for part in ("arm", "gripper"):
            topic = f"/{side}_{part}/joint_states"
            subscriptions.append(node.create_subscription(JointState, topic,
                lambda message, topic=topic: receive(topic, message),
                QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)))

    def watch_parent():
        sys.stdin.buffer.read(1)
        stopping.set()

    threading.Thread(target=watch_parent, daemon=True).start()
    try:
        while not stopping.is_set():
            rclpy.spin_once(node, timeout_sec=.1)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
