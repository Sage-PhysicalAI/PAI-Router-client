# SPDX-License-Identifier: MIT
"""``robotctl wetlab``: drive the MaaS wet-lab workflow API from the command line.

    robotctl wetlab list  --gateway https://gw.example.com
    robotctl wetlab show full_flow --gateway https://gw.example.com
    robotctl wetlab run full_flow --gateway https://gw.example.com \\
        --callback-url http://labos:8000/api/v1/signals --watch
    robotctl wetlab signal <run_id> DemoStart --gateway https://gw.example.com
    robotctl wetlab watch <run_id> --until-signal FeedingDone --gateway https://gw.example.com
    robotctl wetlab status <run_id> --wait 30 --gateway https://gw.example.com
    robotctl wetlab logs <run_id> --gateway https://gw.example.com
    robotctl wetlab cancel <run_id> --gateway https://gw.example.com
    robotctl wetlab runners --gateway https://gw.example.com
    robotctl wetlab runner --runner-id proteinlab-1 --robots g203=192.0.2.203,g202=192.0.2.202 \\
        --gateway https://gw.example.com

``--gateway`` defaults to ``$MAAS_WETLAB_GATEWAY`` (or ``$MAAS_GATEWAY_URL``); the key is
resolved like every other robotctl command (``--key``, ``$VLA_MAAS_API_KEY``, stored key).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

from vla_maas_robot.credentials import resolve_key
from vla_maas_robot.wetlab import TERMINAL_STATUSES, WetLabClient, WetLabError


def _add_common_options(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    # The same flags are accepted both before and after the sub-subcommand
    # (``wetlab --gateway X list`` and ``wetlab list --gateway X``). On the
    # sub-subparsers the defaults are suppressed so they never overwrite a value
    # already parsed on the parent parser.
    parser.add_argument(
        "--gateway", default=argparse.SUPPRESS if suppress_defaults else None,
        help="wet-lab service URL (default: $MAAS_WETLAB_GATEWAY)",
    )
    parser.add_argument(
        "--key", default=argparse.SUPPRESS if suppress_defaults else None,
        help="tenant API key (default: $VLA_MAAS_API_KEY, then stored key)",
    )
    parser.add_argument(
        "--key-env", default=argparse.SUPPRESS if suppress_defaults else "VLA_MAAS_API_KEY",
    )
    parser.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS if suppress_defaults else False,
        help="print raw JSON",
    )


def add_subparser(sub: argparse._SubParsersAction) -> None:
    """Register ``robotctl wetlab`` on the robotctl subparser action."""
    common = argparse.ArgumentParser(add_help=False)
    _add_common_options(common, suppress_defaults=True)

    wetlab = sub.add_parser("wetlab", help="multi-robot wet-lab workflows (MaaS wet-lab workflow API)")
    _add_common_options(wetlab, suppress_defaults=False)
    wsub = wetlab.add_subparsers(dest="wetlab_cmd", required=True)

    def add(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return wsub.add_parser(name, parents=[common], **kwargs)

    add("list", help="list available workflows")
    add("actions", help="show robot blocks and approved instruction sequences")
    action = add("action", help="run a confirmed action on the edge runner")
    target = action.add_mutually_exclusive_group(required=True)
    target.add_argument("--instruction")
    target.add_argument("--blocks", type=int, nargs="+")
    action.add_argument("--runner", required=True)
    action.add_argument("--model", choices=["sagevla-a2-g2"], help="catalog route (no neural inference)")
    action.add_argument("--watch", action="store_true")

    show = add("show", help="show one workflow definition")
    show.add_argument("name")

    run = add("run", help="start one workflow run")
    run.add_argument("name")
    run.add_argument("--robot", action="append", default=[], metavar="ROLE=ROBOT_ID",
                     help="map a workflow robot role to a robot id (repeatable; default role=robot id)")
    run.add_argument("--runner", default=None, help="edge runner id (implies --transport runner)")
    run.add_argument("--transport", choices=("direct", "runner"), default=None)
    run.add_argument("--callback-url", default=None, help="URL that external send-signal nodes POST to")
    run.add_argument("--watch", action="store_true", help="follow the run until it finishes")

    signal = add("signal", help="send a signal to a run")
    signal.add_argument("run_id")
    signal.add_argument("signal")
    signal.add_argument("--payload", default=None, help="JSON object payload (default {})")
    signal.add_argument("--source", default="maas-client")

    status = add("status", help="show run status")
    status.add_argument("run_id")
    status.add_argument("--wait", type=int, default=0, help="long-poll seconds (0-300)")

    watch = add("watch", help="follow a run until it finishes or a signal arrives")
    watch.add_argument("run_id")
    watch.add_argument("--until-signal", default=None)
    watch.add_argument("--timeout", type=float, default=None)
    watch.add_argument("--interval", type=float, default=1.0)

    logs = add("logs", help="show run node results and events")
    logs.add_argument("run_id")
    logs.add_argument("--limit", type=int, default=200)

    cancel = add("cancel", help="cancel a run")
    cancel.add_argument("run_id")
    cancel.add_argument("--reason", default=None)

    add("runners", help="list connected edge runners")

    runner = add("runner", help="run this host as an edge runner for the robot LAN")
    runner.add_argument("--runner-id", required=True)
    runner.add_argument("--robots", default=None, help="g203=192.0.2.203,g202=192.0.2.202")
    runner.add_argument("--config", default=None, help="YAML with robots: {id: {ip, mqtt_port, gripper_port, gripper_token}}")


def _gateway(args: argparse.Namespace) -> str:
    gateway = args.gateway or os.environ.get("MAAS_WETLAB_GATEWAY") or os.environ.get("MAAS_GATEWAY_URL")
    if not gateway:
        raise SystemExit("--gateway is required (or set MAAS_WETLAB_GATEWAY)")
    return gateway


def _client(args: argparse.Namespace) -> WetLabClient:
    gateway = _gateway(args)
    key = resolve_key(gateway, args.key, args.key_env)
    return WetLabClient(gateway, key)


def _parse_robots(items: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"--robot expects ROLE=ROBOT_ID, got {item!r}")
        role, robot_id = item.split("=", 1)
        mapping[role.strip()] = robot_id.strip()
    return mapping


def _print_snapshot(snapshot: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(snapshot, indent=2, ensure_ascii=False))
        return
    print(f"run {snapshot['run_id']} workflow={snapshot['workflow']} status={snapshot['status']}")
    if snapshot.get("error"):
        print(f"error: {snapshot['error']}")
    for node in snapshot.get("nodes", []):
        if node["status"] == "pending":
            continue
        robot = f" [{node['robot']}]" if node.get("robot") else ""
        detail = f" - {node['detail']}" if node.get("detail") else ""
        print(f"  {node['id']:<32} {node['type']:<12}{robot:<8} {node['status']}{detail}")
    for entry in snapshot.get("signals_received", []):
        print(f"  signal received: {entry['signal']} (source={entry.get('source')}, at={entry.get('at')})")
    for entry in snapshot.get("signals_sent", []):
        state = "delivered" if entry.get("delivered") else "not delivered"
        print(f"  signal sent:     {entry['signal']} ({state})")


def _watch(client: WetLabClient, run_id: str, until_signal: str | None, timeout: float | None,
           interval: float, as_json: bool) -> dict[str, Any]:
    deadline = time.monotonic() + timeout if timeout else None
    seen_nodes: dict[str, str] = {}
    seen_signals = 0
    seen_sent = 0
    while True:
        snapshot = client.get_run(run_id)
        if as_json:
            for node in snapshot["nodes"]:
                previous = seen_nodes.get(node["id"])
                if previous != node["status"] and node["status"] != "pending":
                    seen_nodes[node["id"]] = node["status"]
                    print(json.dumps({"type": "node", **node}, ensure_ascii=False))
            received = snapshot.get("signals_received", [])
            while seen_signals < len(received):
                print(json.dumps({"type": "signal_received", **received[seen_signals]}, ensure_ascii=False))
                seen_signals += 1
            sent = snapshot.get("signals_sent", [])
            while seen_sent < len(sent):
                print(json.dumps({"type": "signal_sent", **sent[seen_sent]}, ensure_ascii=False))
                seen_sent += 1
        else:
            for node in snapshot["nodes"]:
                previous = seen_nodes.get(node["id"])
                if previous != node["status"] and node["status"] != "pending":
                    seen_nodes[node["id"]] = node["status"]
                    robot = f" [{node['robot']}]" if node.get("robot") else ""
                    detail = f" - {node['detail']}" if node.get("detail") else ""
                    print(f"{time.strftime('%H:%M:%S')} node {node['id']}{robot} {node['status']}{detail}")
            received = snapshot.get("signals_received", [])
            while seen_signals < len(received):
                print(f"{time.strftime('%H:%M:%S')} signal received: {received[seen_signals]['signal']}")
                seen_signals += 1
            sent = snapshot.get("signals_sent", [])
            while seen_sent < len(sent):
                entry = sent[seen_sent]
                print(f"{time.strftime('%H:%M:%S')} signal sent: {entry['signal']} delivered={entry.get('delivered')}")
                seen_sent += 1
        if until_signal and any(entry.get("signal") == until_signal for entry in snapshot.get("signals_received", [])):
            return snapshot
        if snapshot["status"] in TERMINAL_STATUSES:
            if not as_json:
                print(f"run {snapshot['status']}" + (f": {snapshot['error']}" if snapshot.get("error") else ""))
            return snapshot
        if deadline is not None and time.monotonic() >= deadline:
            raise WetLabError(0, f"timed out after {timeout}s watching run {run_id}")
        time.sleep(interval)


def cmd_wetlab(args: argparse.Namespace) -> int:
    """Entry point for ``robotctl wetlab``."""
    command = args.wetlab_cmd
    try:
        if command == "runner":
            from vla_maas_robot.wetlab_runner import EdgeRunner, load_robots

            gateway = _gateway(args)
            key = resolve_key(gateway, args.key, args.key_env)
            if not key:
                print(f"no API key: pass --key, set ${args.key_env}, or run robotctl login --gateway {gateway}")
                return 2
            robots = load_robots(args.robots, args.config)
            if not robots:
                print("no robots configured: pass --robots g203=192.0.2.203,... or --config FILE")
                return 2
            runner = EdgeRunner(gateway, key, args.runner_id, robots, log_fn=lambda *a: print(time.strftime("%H:%M:%S"), *a))
            try:
                runner.run_forever()
            except KeyboardInterrupt:
                pass
            return 0

        client = _client(args)

        if command == "actions":
            print(json.dumps(client.list_actions(), indent=2, ensure_ascii=False))
            return 0

        if command == "action":
            opts = {"model": args.model} if args.model else {}
            run = client.run_action(runner=args.runner, instruction=args.instruction, blocks=args.blocks, **opts)
            print(json.dumps(run.snapshot, ensure_ascii=False) if args.json else run.run_id)
            if args.watch:
                final = _watch(client, run.run_id, None, None, 1.0, args.json)
                return 0 if final["status"] == "finished" else 1
            return 0

        if command == "list":
            workflows = client.list_workflows()
            if args.json:
                print(json.dumps(workflows, indent=2, ensure_ascii=False))
            else:
                for workflow in workflows:
                    signals = ", ".join(workflow.get("signals") or []) or "-"
                    print(f"{workflow['name']}: {workflow.get('title', '')}  robots: {', '.join(workflow.get('robots') or [])}  "
                          f"nodes: {workflow.get('node_count')}  signals: {signals}")
            return 0

        if command == "show":
            definition = client.get_workflow(args.name)
            print(json.dumps(definition, indent=2, ensure_ascii=False))
            return 0

        if command == "runners":
            runners = client.runners()
            if args.json:
                print(json.dumps(runners, indent=2, ensure_ascii=False))
            elif not runners:
                print("no edge runners connected")
            else:
                for runner in runners:
                    print(f"{runner['runner_id']}: robots={', '.join(runner.get('robots') or [])} pending={runner.get('pending_commands', 0)}")
            return 0

        if command == "run":
            run = client.create_run(
                args.name,
                robots=_parse_robots(args.robot) or None,
                runner=args.runner,
                callback_url=args.callback_url,
                transport=args.transport,
            )
            if args.json:
                print(json.dumps(run.snapshot, indent=2, ensure_ascii=False))
            else:
                print(run.run_id)
            if args.watch:
                _watch(client, run.run_id, None, None, 1.0, args.json)
            return 0

        if command == "signal":
            payload = json.loads(args.payload) if args.payload else {}
            response = client.signal(args.run_id, args.signal, payload, source=args.source)
            print(json.dumps(response, indent=2, ensure_ascii=False) if args.json else
                  f"accepted {response.get('signal')} -> {', '.join(response.get('delivered_to') or []) or 'no matching waiter'}")
            return 0

        if command == "status":
            snapshot = client.get_run(args.run_id, wait=args.wait)
            _print_snapshot(snapshot, args.json)
            return 0

        if command == "watch":
            _watch(client, args.run_id, args.until_signal, args.timeout, args.interval, args.json)
            return 0

        if command == "logs":
            logs = client.logs(args.run_id)
            if args.json:
                print(json.dumps(logs, indent=2, ensure_ascii=False))
            else:
                print(f"run {logs['run_id']} workflow={logs['workflow']} status={logs['status']}")
                if logs.get("error"):
                    print(f"error: {logs['error']}")
                for node in logs.get("nodes", []):
                    if node["status"] == "pending":
                        continue
                    detail = f" - {node['detail']}" if node.get("detail") else ""
                    print(f"  {node['id']:<32} {node['status']:<12}{detail}")
                for event in logs.get("events", [])[-args.limit:]:
                    print(f"  #{event['id']} {event['at']} {event['kind']} {event.get('node_id') or ''}")
            return 0

        if command == "cancel":
            snapshot = client.cancel(args.run_id, reason=args.reason)
            _print_snapshot(snapshot, args.json)
            return 0

        print(f"unknown wetlab command: {command}", file=sys.stderr)
        return 2
    except WetLabError as exc:
        print(exc)
        return 2
