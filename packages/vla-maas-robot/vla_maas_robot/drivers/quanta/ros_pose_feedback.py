# SPDX-License-Identifier: MIT
"""Container-side read-only ROS subscriber for joint, gripper and native end-pose feedback."""

import json
import sys
import threading
import time

import rclpy
from geometry_msgs.msg import PoseStamped
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import JointState


def main():
    rclpy.init()
    node = Node("maas_quanta_pose_feedback")
    stopping = threading.Event()
    last = {}
    subscriptions = []
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)

    def fresh(topic, stamp):
        now = time.monotonic()
        if not -0.1 <= time.time() - stamp < 0.15 or now - last.get(topic, 0) < 0.02:
            return False
        last[topic] = now
        return True

    def joint(topic, message):
        stamp = message.header.stamp.sec + message.header.stamp.nanosec / 1e9
        if fresh(topic, stamp):
            print(json.dumps(dict(topic=topic, stamp=stamp, names=list(message.name),
                                  positions=list(message.position), velocities=list(message.velocity),
                                  efforts=list(message.effort))), flush=True)

    def pose(topic, message):
        stamp = message.header.stamp.sec + message.header.stamp.nanosec / 1e9
        if fresh(topic, stamp):
            p, q = message.pose.position, message.pose.orientation
            print(json.dumps(dict(topic=topic, stamp=stamp, frame=message.header.frame_id,
                                  position=[p.x, p.y, p.z], orientation=[q.x, q.y, q.z, q.w])), flush=True)

    for side in ("left", "right"):
        for part in ("arm", "gripper"):
            topic = f"/{side}_{part}/joint_states"
            subscriptions.append(node.create_subscription(
                JointState, topic, lambda message, topic=topic: joint(topic, message), qos))
        topic = f"/{side}_arm/end_pose"
        subscriptions.append(node.create_subscription(
            PoseStamped, topic, lambda message, topic=topic: pose(topic, message), qos))

    threading.Thread(target=lambda: (sys.stdin.buffer.read(1), stopping.set()), daemon=True).start()
    try:
        while not stopping.is_set():
            rclpy.spin_once(node, timeout_sec=0.1)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
