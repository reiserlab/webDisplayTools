#!/usr/bin/env python3
"""daq_viz_node.py — the controller as a DAQ, as ROS topics Foxglove can plot (layout foxglove/arena-daq-demo.json).

The Studio reads the controller's Analog In and its processor load over USB and, with the rig
bridge connected, streams them as rows; the gateway (bridge_node.py) publishes every Studio
message on `/arena/browser` (std_msgs/String JSON). This node turns those rows into numbers:

  std_msgs/Float64 (plot as `<topic>.data`)
    /viz/daq/analog_in_1_v, /viz/daq/analog_in_2_v   volts, one message per Studio reading
                                                     (the Analog In tool's rate: 2 to 50 Hz)
    /viz/daq/analog_out_v                            the Analog Out level the controller confirmed (I/O tool), volts
    /viz/daq/analog_in_rate_hz                       measured rate of those readings (1 Hz update)
    /viz/daq/load/busy_pct                           share of the last second the main loop was working
    /viz/daq/load/isr_pct                            share inside interrupts (already counted in busy)
    /viz/daq/load/input_pct, commands_pct, display_pct, background_pct, output_pct
                                                     where the busy time goes (they sum to busy)
    /viz/daq/load/loop_hz                            main-loop passes per second
    /viz/daq/analog_in_streamed                      Analog In readings streamed since this node started
                                                     (they are live only: never written to a run log)
    /viz/daq/log_rows_sent                           tagged rows the Studio sent for the run log the gateway
                                                     acknowledged (controller load and events); 0 with no log.
                                                     Sent, not the gateway's own count of what it wrote
    /viz/daq/controller/uptime_s, loop_max_ms        since the last reset; slowest main-loop pass of the last second
    /viz/daq/controller/frames_per_s, sd_reads_per_s display frames sent to the panels, SD-card reads
    /viz/daq/controller/frame_index                  the frame being shown
    /viz/daq/panels/temp_min_c, temp_max_c, temp_mean_c, /viz/daq/panels/reporting
                                                     the panels that reported in the last 3 s (the Studio's
                                                     Panels info tool must be open, Console view; panels report while a pattern is shown)
    /viz/host/cpu_pct, mem_pct, net_mb_s, disk_mb_s  this PC, from the rig's host monitor (/rig/host): CPU as
                                                     % of all cores, memory % used, network and disk MB/s
  std_msgs/String
    /viz/daq/status           "LIVE 10 Hz" | "NO DATA"            the Analog In stream
    /viz/daq/activity         "DISPLAYING" | "IDLE" | "NO DATA"   the controller's own flag (else the load's display share)
    /viz/daq/logging          "LOGGING 1,234 rows sent" | "NOT LOGGING" | "NO DATA"
    /viz/daq/streamed         "1,234 readings"                    Analog In readings streamed since this node started
    /viz/daq/controller/text  "UP 2 h 13 min" | "NO DATA"
    /viz/daq/panels/temp      "31.2 to 36.8 °C (18 panels)" | "NO PANEL REPORTS" | "NO DATA"

Pure presentation: nothing here is logged or fed back. The conversion is nodes/daq_viz_core.py
(no ROS; tests/test_daq_viz.py).

    pixi run daq-viz            # beside `pixi run rig -- --no-fictrac --foxglove`
"""

from __future__ import annotations

import argparse
import sys
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import Float64, String

from rig_nodes._common import RELIABLE_QOS, spin

import daq_viz_core as core


class DaqVizNode(Node):
    def __init__(self, args):
        super().__init__("daq_viz")
        self.core = core.DaqViz(stale_s=args.stale_s, display_on_pct=args.display_on_pct)
        self.p_float = {t: self.create_publisher(Float64, t, 10) for t in core.FLOAT_TOPICS}
        self.p_text = {t: self.create_publisher(String, t, 10) for t in core.TEXT_TOPICS}
        self.create_subscription(String, "/arena/browser", self._browser, RELIABLE_QOS)
        # The host monitor publishes rig_interfaces/HostStats where that package is installed (the
        # `typed` environment), else the same fields as JSON text. Subscribe to what this environment has.
        try:
            from rig_interfaces.msg import HostStats
            self.create_subscription(HostStats, core.HOST_TOPIC_IN, self._host_typed, 10)
        except (ImportError, AttributeError):
            self.create_subscription(String, core.HOST_TOPIC_IN, self._host, 10)
        self.create_timer(1.0, self._tick)
        self.get_logger().info("up: /arena/browser rows → /viz/daq/* (Analog In, controller load and health, panel temperatures, log rows sent)")

    def _publish(self, topic: str, value) -> None:
        if topic in self.p_text:
            m = String()
            m.data = str(value)
            self.p_text[topic].publish(m)
        else:
            m = Float64()
            m.data = float(value)
            self.p_float[topic].publish(m)

    def _browser(self, msg: String) -> None:
        try:   # presentation only: one bad message must never end the node
            for topic, value in self.core.on_browser(msg.data, time.monotonic()):
                self._publish(topic, value)
        except Exception as e:  # noqa: BLE001
            self.get_logger().warning(f"skipped one /arena/browser message: {e!r}", throttle_duration_sec=5.0)

    def _host(self, msg: String) -> None:
        for topic, value in core.host_values(msg.data):
            self._publish(topic, value)

    def _host_typed(self, m) -> None:
        try:
            sample = {"cpu_busy_cores_mean": m.cpu_busy_cores_mean, "core_busy_mean": list(m.core_busy_mean),
                      "mem_used_mb": m.mem_used_mb, "mem_total_mb": m.mem_total_mb,
                      "nets": [{"rx_mb_per_s": n.rx_mb_per_s, "tx_mb_per_s": n.tx_mb_per_s} for n in m.nets],
                      "disks": [{"read_mb_per_s": d.read_mb_per_s, "write_mb_per_s": d.write_mb_per_s} for d in m.disks]}
        except AttributeError:
            return
        for topic, value in core.host_sample_values(sample):
            self._publish(topic, value)

    def _tick(self) -> None:
        for topic, value in self.core.tick(time.monotonic()):
            self._publish(topic, value)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--stale-s", type=float, default=2.0, help="seconds without an Analog In reading before the status reads NO DATA (default: 2)")
    p.add_argument("--display-on-pct", type=float, default=1.0,
                   help="display share of the load, in percent, from which the activity reads DISPLAYING when the Studio does not send the controller's flag (default: 1)")
    args, ros_args = p.parse_known_args(argv)
    rclpy.init(args=ros_args)
    node = DaqVizNode(args)
    spin(node)
    print("[daq-viz] stopped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
