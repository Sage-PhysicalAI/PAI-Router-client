# SPDX-License-Identifier: MIT
# Runs INSIDE the vendor container (ex001-robot_client-1) under its ROS 2 Python; never imported by
# vla_maas_robot. From dream-quanta-x1-pro/src/ros_native_home.py.
"""Manufacturer ROS mode-9 homing. No SDK/gRPC, enable, lift or head commands.

Run with --execute to home; without it, only reports fresh feedback.
"""
import argparse
import json
import math
import time
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import JointState
from protocol.msg import ModeControllerEnabledStatus
from protocol.srv import SwitchControllerMode, SwitchSdkControllerMode


def run(node, execute):
    samples={};mode={}
    def joints(side,msg):
        stamp=msg.header.stamp.sec+msg.header.stamp.nanosec/1e9
        names=[f'{side}_arm_joint{i}' for i in range(1,7)]
        indices=[msg.name.index(name) for name in names]
        samples[side]=dict(q=[msg.position[i] for i in indices],
            dq=[msg.velocity[i] for i in indices],stamp=stamp,received=time.monotonic())
    def status(msg):
        mode.update(mode=msg.mode,ready=msg.ready,planner=msg.motion_planner_status,received=time.monotonic())
    subscriptions=[node.create_subscription(JointState,f'/{side}_arm/joint_states',
        lambda msg,side=side:joints(side,msg),qos_profile_sensor_data) for side in ('left','right')]
    subscriptions.append(node.create_subscription(ModeControllerEnabledStatus,
        '/realtime_controller_manager/mode_controller_enabled_status',status,10))
    def fresh():
        return all(side in samples and 0<=time.monotonic()-samples[side]['received']<.2
            and -.1<=time.time()-samples[side]['stamp']<.2 for side in ('left','right'))
    def wait(predicate,seconds,description):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            rclpy.spin_once(node,timeout_sec=.02)
            if predicate():return
        raise RuntimeError(description)
    def call(kind,path,request):
        client=node.create_client(kind,path)
        try:
            if not client.wait_for_service(timeout_sec=3):raise RuntimeError(f'Missing service {path}')
            future=client.call_async(request)
            wait(future.done,35,f'Service timed out: {path}; no retry issued')
            return future.result()
        finally:node.destroy_client(client)
    def switch(value):
        response=call(SwitchControllerMode,'/realtime_controller_manager/switch_controller_mode',
                      SwitchControllerMode.Request(mode=value))
        if response.status!=1:raise RuntimeError(f'Mode {value} refused: status={response.status}')
    wait(fresh,5,'No fresh dual-arm feedback before homing')
    if not execute:return dict(read_only=True,arms=samples,mode=mode)
    started=time.monotonic()
    switch(1)
    switch(9)
    def complete():
        if mode.get('mode')==9 and mode.get('received',0)>=started and mode.get('planner')==4:
            raise RuntimeError('Manufacturer mode-9 planner reported ERROR')
        return (mode.get('mode')==9 and mode.get('received',0)>=started
                and mode.get('ready') and mode.get('planner')==3 and fresh()
                and all(all(math.isfinite(v) and abs(v)<=.05 for v in sample['q'])
                    and all(math.isfinite(v) and abs(v)<=.05 for v in sample['dq'])
                    for sample in samples.values()))
    wait(complete,35,'Mode-9 homing did not finish with fresh, stationary near-zero feedback')
    # Remain in mode 9 for the requested settling period; continue processing feedback.
    settled=time.monotonic()+2.
    wait(lambda:time.monotonic()>=settled and complete(),5,'Feedback/position lost during home settling')
    switch(1)
    response=call(SwitchSdkControllerMode,'/application/switch_sdk_controller_mode',
                  SwitchSdkControllerMode.Request(control_type=0,control_mode=1))
    if not response.res:raise RuntimeError(f'Cannot restore SDK joint controller: {response.error_reason}')
    wait(fresh,3,'No fresh feedback after restoring SDK joint controller')
    return dict(read_only=False,home_mode=9,restored_sdk_joint_mode=True,settle_s=2.,arms=samples)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--execute',action='store_true');args=parser.parse_args()
    rclpy.init();node=Node('dream_native_arm_home')
    try:print(json.dumps(run(node,args.execute)),flush=True)
    except Exception as error:
        print(json.dumps({'error':str(error)}),flush=True);raise SystemExit(1)
    finally:node.destroy_node();rclpy.shutdown()


if __name__=='__main__':main()
