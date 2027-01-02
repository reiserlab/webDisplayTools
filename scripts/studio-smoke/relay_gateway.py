#!/usr/bin/env python3
"""A bridge for the browser checks: fictrac-bridge/bridge.py with the remote-control relay.

    python scripts/studio-smoke/relay_gateway.py [--record mcap] --ws-port N --log-dir DIR

The rig gateway (rig/nodes/bridge_node.py) is bridge.py plus ROS, MCAP bags and the relay
rig/nodes/remote_relay.py. It needs the ROS environment of rig/, which `pixi run test` does
not have. This program joins the two parts that need no ROS, both unchanged, so that a page
in remote-control mode and rig/nodes/studio_remote.py meet the relay they meet on a rig.
No bag is written: `--record mcap` only makes `hello_ack` say what the rig gateway says,
for the check of what the page shows. Every other argument goes to bridge.py.
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / 'fictrac-bridge'), str(REPO / 'rig' / 'nodes')]
import bridge as B  # noqa: E402
from remote_relay import RemoteRelay  # noqa: E402

state = {'relay': None, 'record': None}
bridge_dispatcher = B.make_dispatcher


def make_dispatcher(pipeline, log, inputs):
    plain = bridge_dispatcher(pipeline, log, inputs)

    async def send(ws, msg):
        try:
            await ws.send(json.dumps(msg))
        except B.ConnectionClosed:
            pass

    def close_log():
        log.close()
        return {}

    relay = state['relay'] = RemoteRelay(
        send=send,
        publish=lambda msg, record_only=False: None,
        log_active=lambda: log.active,
        log_bag=lambda: log.current_name,
        close_log=close_log,
        record_request=lambda raw, rx_ms, ros: None,
        warn=lambda text: print('[remote] ' + text, file=sys.stderr),
    )

    async def dispatch(raw, websocket=None):
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        kind = obj.get('type') if isinstance(obj, dict) else None
        if kind == 'hello':
            ack = {'type': 'hello_ack', 'bridge': B.BRIDGE_VERSION, 'levels': list(B.LOG_LEVELS),
                   'level': log.level, 'logging': log.active, 'remote': True}
            if state['record']:
                ack['record'] = state['record']
            await send(websocket, ack)
        elif kind == 'remote_attach':
            await relay.on_attach(websocket, obj)
        elif kind == 'run_request':
            await relay.on_request(websocket, obj, raw)
        elif kind == 'run_status':
            await relay.on_status(websocket, obj)
        else:
            was = log.active
            await plain(raw, websocket)
            if log.active and not was:
                relay.on_log_open()

    return dispatch


class Hub(B.Hub):
    async def serve_client(self, websocket):
        try:
            await super().serve_client(websocket)
        finally:
            await state['relay'].on_disconnect(websocket)


if __name__ == '__main__':
    argv = sys.argv[1:]
    if '--record' in argv:
        i = argv.index('--record')
        state['record'] = argv[i + 1]
        del argv[i:i + 2]
    B.make_dispatcher, B.Hub = make_dispatcher, Hub
    raise SystemExit(B.main(argv))
