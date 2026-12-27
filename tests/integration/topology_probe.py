#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""What a gateway server sends and receives on each of its networks, for interconnect_gateway_scenario.py: run in the
gateway's network namespace, it reads every packet of the interfaces until its standard input ends, then writes one JSON
object: interface -> {"addresses": the IPv4 addresses seen, "streams": the payload of each TCP or UDP flow, base64}.

Specifications: none (a packet capture for TS 24.379 V19.7.0 clause 6.8.2 step 3, Rel-19).
"""

import base64
from collections import defaultdict
import json
import select
import socket
import sys

IPV4, TCP, UDP = 0x0800, 6, 17

capture = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
capture.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
addresses, streams, sequences = defaultdict(set), defaultdict(bytes), {}
print('capturing', flush=True)
while True:
    ready, _, _ = select.select([capture, sys.stdin], [], [])
    if sys.stdin in ready:
        break
    frame, source = capture.recvfrom(65535)
    interface, protocol = source[0], int.from_bytes(frame[12:14], 'big')
    if interface == 'lo' or protocol != IPV4:
        continue
    packet = frame[14 : 14 + int.from_bytes(frame[16:18], 'big')]
    start, kind = (packet[0] & 15) * 4, packet[9]
    ends = socket.inet_ntoa(packet[12:16]), socket.inet_ntoa(packet[16:20])
    addresses[interface].update(ends)
    if kind not in (TCP, UDP):
        continue
    ports = int.from_bytes(packet[start : start + 2], 'big'), int.from_bytes(packet[start + 2 : start + 4], 'big')
    flow = (interface, kind, ends, ports)
    if kind == TCP:
        payload = packet[start + (packet[start + 12] >> 4) * 4 :]
        sequence = int.from_bytes(packet[start + 4 : start + 8], 'big')
        if not payload or sequence == sequences.get(flow):
            continue  # an acknowledgement, or the last segment again
        sequences[flow] = sequence
    else:
        payload = packet[start + 8 :]
    if len(streams[flow]) < 4 << 20:
        streams[flow] += payload
result = {
    interface: dict(addresses=sorted(seen),
                    streams=[base64.b64encode(data).decode() for flow, data in streams.items() if flow[0] == interface])
    for interface, seen in addresses.items()
}  # fmt: skip
print(json.dumps(result))
