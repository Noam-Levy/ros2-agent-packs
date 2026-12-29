#!/usr/bin/env python3
"""Write one snapshot of the ROS 2 graph that is running now. Run it where ROS 2 is sourced.

It creates one node, reads the graph metadata and stops. It subscribes to no topic, calls no service and starts no process.
"""

# This file is also piped into containers, so it must not import the other scripts.
import argparse
import json
import math
import os
import re
import socket
import sys
import time


FORMAT, VERSION = "ros2-system-map-snapshot", 1
NODE_NAME = "_ros2_system_map_snapshot"
# The middleware reports this name until it knows which node owns an endpoint.
UNKNOWN_NODE = "_NODE_NAME_UNKNOWN_"
POLL_SECONDS = 0.25


def full_name(name, namespace):
    return f"{namespace.rstrip('/')}/{name}"


def without_host(name):
    """Hide the computer in an anonymous name: launch writes `<name>_<host>_<process id>_<number>`."""
    host = re.sub(r"[.:-]", "_", socket.gethostname())
    return re.sub(rf"_{re.escape(host)}(?=_\d+_\d+)", "_HOST", name) if host else name


def policy(value):
    name = value.name.lower()
    return None if name == "unknown" else name


def seconds(duration):
    value = duration.nanoseconds
    # Zero means "not specified"; each middleware has its own largest value for "infinite".
    return "infinite" if value <= 0 or value >= 2 ** 31 * 10 ** 9 - 10 ** 9 else round(value / 1e9, 6)


def quality(info):
    qos = info.qos_profile
    history = policy(qos.history)
    return {"history": history, "depth": qos.depth if history == "keep_last" else None,
            "reliability": policy(qos.reliability), "durability": policy(qos.durability), "deadline": seconds(qos.deadline),
            "lifespan": seconds(qos.lifespan), "liveliness": policy(qos.liveliness),
            "liveliness_lease_duration": seconds(qos.liveliness_lease_duration)}


def read_graph(node):
    """Return the graph without this node, or None when a node left while it was read."""
    from rclpy.action import get_action_client_names_and_types_by_node, get_action_server_names_and_types_by_node
    from rclpy.node import NodeNameNonExistentError

    nodes, unattributed = {}, []
    own = node.get_fully_qualified_name()
    for name, namespace in node.get_node_names_and_namespaces():
        full = full_name(name, namespace)
        if full == own or name == UNKNOWN_NODE:
            continue
        if full in nodes:
            nodes[full]["count"] += 1
            continue
        nodes[full] = {"name": full, "count": 1, "endpoints": []}
        reads = (("service", "server", node.get_service_names_and_types_by_node),
                 ("service", "client", node.get_client_names_and_types_by_node),
                 ("action", "server", lambda *names: get_action_server_names_and_types_by_node(node, *names)),
                 ("action", "client", lambda *names: get_action_client_names_and_types_by_node(node, *names)))
        for kind, role, read in reads:
            try:
                found = read(name, namespace)
            except NodeNameNonExistentError:
                return None
            nodes[full]["endpoints"] += [{"kind": kind, "role": role, "name": topic, "interface_type": interface, "qos": None}
                                         for topic, types in found for interface in types]
    for topic, _ in node.get_topic_names_and_types():
        for role, read in (("publisher", node.get_publishers_info_by_topic), ("subscriber", node.get_subscriptions_info_by_topic)):
            for info in read(topic):
                full = full_name(info.node_name, info.node_namespace)
                endpoint = {"kind": "topic", "role": role, "name": topic, "interface_type": info.topic_type, "qos": quality(info)}
                if full != own:
                    (nodes[full]["endpoints"] if full in nodes else unattributed).append(endpoint)

    for record in [*nodes.values(), {"endpoints": unattributed}]:
        for item in [record, *record["endpoints"]]:
            if "name" in item:
                item["name"] = without_host(item["name"])
        record["endpoints"].sort(key=lambda item: (item["kind"], item["role"], item["name"], json.dumps(item)))
    return {"nodes": sorted(nodes.values(), key=lambda item: item["name"]), "unattributed": unattributed}


def wait_for_graph(node, quiet, timeout):
    """Read the graph until it stays the same for `quiet` seconds. Discovery has no signal that it is complete."""
    started = changed = time.monotonic()
    last = None
    while True:
        seen, now = read_graph(node), time.monotonic()
        if seen is None or seen != last:
            changed = now
        last = seen or last
        settled = last is not None and now - changed >= quiet
        if settled or now - started >= timeout:
            return last, {"waited": round(now - started, 1), "quiet": quiet, "settled": settled}
        time.sleep(POLL_SECONDS)


def positive(text):
    value = float(text)
    if not 0 < value < math.inf:
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", help="JSON file to write")
    # Fast DDS repeats its announcement every 3 s, so a shorter quiet time can miss a node.
    parser.add_argument("--quiet", type=positive, default=4.0, metavar="SECONDS",
                        help="the graph is complete when it does not change for this time (default: %(default)s)")
    parser.add_argument("--timeout", type=positive, default=30.0, metavar="SECONDS",
                        help="stop waiting after this time and mark the snapshot as not settled (default: %(default)s)")
    args = parser.parse_args()
    try:
        import rclpy
        from rclpy.utilities import get_rmw_implementation_identifier
    except ImportError as error:
        sys.exit(f"error: cannot import rclpy ({error}); source ROS 2 in this shell first")

    context = rclpy.Context()
    rclpy.init(args=[], context=context)
    try:
        node = rclpy.create_node(NODE_NAME, context=context, use_global_arguments=False, enable_rosout=False,
                                 start_parameter_services=False)
        found, discovery = wait_for_graph(node, args.quiet, args.timeout)
        captured = time.gmtime()
        environment = {"ros_distro": os.environ.get("ROS_DISTRO"), "rmw": get_rmw_implementation_identifier(),
                       "domain_id": context.get_domain_id()}
        node.destroy_node()
    finally:
        rclpy.shutdown(context=context)
    if found is None:
        sys.exit("error: the graph changed during each read; no snapshot was written")
    snapshot = {"format": FORMAT, "version": VERSION, "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", captured),
                "environment": environment, "discovery": discovery, **found}
    with open(args.output, "w", encoding="utf-8") as file:
        json.dump(snapshot, file, indent=1)
        file.write("\n")
    print(f"Captured {len(found['nodes'])} node names in {discovery['waited']} s", file=sys.stderr)
    if not discovery["settled"]:
        print("warning: the graph still changed at the timeout, so the snapshot can be incomplete", file=sys.stderr)
    if not found["nodes"]:
        print("warning: no other node was found; check the domain id, the RMW and the network settings of this shell", file=sys.stderr)


if __name__ == "__main__":
    main()
