#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Files at the size limit between two interconnected MCData systems, and a connection that breaks in the middle of one
(tools/interconnect-lab.py prepare ... --mcdata --large-files).

A broken transfer must leave no part of a file with the recipient, no session open, and the file must arrive whole when it
is asked for or sent again.

Specifications: TS 24.282 V19.7.0 clauses 10.2.4 and 10.2.5, TS 24.582 V19.0.0 clause 7, TS 23.282 V19.10.0 clause 6.6.3.1.4.
"""

import json
import subprocess

from interconnect_data_files_scenario import COMPLETED, downloaded
from interconnect_lab import InterconnectDataLab, USERS

LIMIT = 8 * 1024 * 1024
TOOLS = 'openmcx-dev:0.7'


# A TCP reset in the name of the peer (RFC 9293 section 3.5.2) with the sequence number that the acknowledgements of this
# end show to be the next expected one, until the connection is not in /proc/net/tcp any more; not before
# half a megabyte has come over it.
RESET = """
import json, socket, struct, sys, time
peers, ports, but = json.loads(sys.argv[1])
packed = [socket.inet_aton(peer) for peer in peers]
seen = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3))
seen.settimeout(1)
raw = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_RAW)

def checksum(data):
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 65535)
    return ~(total + (total >> 16)) & 65535

def alive(own, port, peer, other):
    end = lambda address, number: address[::-1].hex().upper() + f":{number:04X}"
    lines = open("/proc/net/tcp").read() + open("/proc/net/tcp6").read()
    return any(end(own, port) in line and end(peer, other) in line and line.split()[3] == "01" for line in lines.splitlines())

first, tried, until = {}, set(), time.time() + 60
while time.time() < until and not any(not alive(*one) for one in tried):
    try:
        packet, link = seen.recvfrom(65535)
    except TimeoutError:
        continue
    head = (packet[0] & 15) * 4
    if link[2] != 4 or packet[9] != 6 or packet[16:20] not in packed:
        continue
    port, other, _, ack = struct.unpack("!HHII", packet[head:head + 12])
    if (ports and not {port, other} & set(ports)) or {port, other} & set(but):
        continue
    own, peer = packet[12:16], packet[16:20]
    one = own, port, peer, other
    if (ack - first.setdefault(one, ack)) % 2**32 < 512 * 1024:
        continue
    tried.add(one)
    reset = struct.pack("!HHIIBBHHH", other, port, ack, 0, 80, 4, 0, 0, 0)
    reset = reset[:16] + struct.pack("!H", checksum(peer + own + struct.pack("!HH", 6, 20) + reset)) + reset[18:]
    raw.sendto(struct.pack("!BBHHHBBH4s4s", 69, 0, 40, 0, 0, 64, 6, 0, peer, own) + reset, (socket.inet_ntoa(own), 0))
print(sum(not alive(*one) for one in tried))
"""


# ------------------------------------------------------------------------------
class Link:
    """The network of one container of a system, slowed down for the time of a with statement."""

    def __init__(self, lab, system, service):
        run = subprocess.run([*lab.compose(system), 'ps', '-q', service], capture_output=True, text=True, check=True)
        self.container = run.stdout.strip()

    # ------------------------------------------------------------------------------
    def shell(self, script):
        """Run a script with the network of the container."""
        return subprocess.run(
            ['docker', 'run', '--rm', '--user', '0', '--cap-add', 'NET_ADMIN', '--cap-add', 'NET_RAW', '--network', f'container:{self.container}',
             TOOLS, 'sh', '-c', script], capture_output=True, text=True, timeout=90, check=True).stdout  # fmt: skip

    # ------------------------------------------------------------------------------
    def __enter__(self):
        """8 Mbit/s: a file at the limit takes some eight seconds."""
        self.shell('for d in /sys/class/net/eth*; do '
                   'tc qdisc add dev ${d##*/} root netem rate 8mbit; done')  # fmt: skip
        return self

    # ------------------------------------------------------------------------------
    def __exit__(self, *_):
        self.shell('for d in /sys/class/net/eth*; do tc qdisc del dev ${d##*/} root; done')

    # ------------------------------------------------------------------------------
    def addresses(self):
        """The addresses of the container."""
        run = subprocess.run(['docker', 'inspect', self.container], capture_output=True, text=True, check=True)
        return [network['IPAddress'] for network in json.loads(run.stdout)[0]['NetworkSettings']['Networks'].values()]

    # ------------------------------------------------------------------------------
    def cut(self, sender, *ports, but=()):
        """Reset the TCP connection over which another Link sends a file, slowly: one with one of these ports, or without one
        of the ports of but; how many are gone. Done here at the receiving end: a reset by the sender would wait behind all
        it has queued."""
        wanted = json.dumps([sender.addresses(), ports, but])
        return int(self.shell(f"python3 -c '{RESET}' '{wanted}'"))


# ------------------------------------------------------------------------------
def media_file(lab, user, name):
    """A file received over the media plane, or {}."""
    return next((entry for entry in lab.data(user, 'media_files') or [] if entry.get('name') == name), {})


# ------------------------------------------------------------------------------
def largest(lab):
    """The largest file: the limit is for what is transferred, and a protected file is a little longer than the file itself."""
    return LIMIT - 16384 if lab.lab['protected'] else LIMIT


# ------------------------------------------------------------------------------
def over_http(lab, label, sender, recipient, home):
    """At the limit, a byte beyond it, and the content servers' connection cut."""
    size = largest(lab)
    name, _ = lab.make_file(sender, label, LIMIT + 1)
    before = len(lab.data(sender, 'files_sent') or [])
    lab.command(sender, f'fd-send {lab.ids[recipient]} /tmp/{name}')
    lab.wait(f'{label} a file of a byte more than the limit is not sent', lambda: lab.logged(sender, 'client_error'))
    lab.check(f'{label} nothing of it left', len(lab.data(sender, 'files_sent') or []) == before)

    name, digest = lab.make_file(sender, label, size)
    message = lab.send_file(f'{label} {sender} sends {recipient} {size} bytes: 202', sender,
                            f'fd-send {lab.ids[recipient]} /tmp/{name}')  # fmt: skip
    lab.wait(f'{label} offered', lambda: lab.offered(recipient, name))
    lab.command(recipient, f'fd-accept {message}')
    downloaded(lab, label, recipient, name, digest)

    name, digest = lab.make_file(sender, label, size)
    message = lab.send_file(f'{label} another one: 202', sender, f'fd-send {lab.ids[recipient]} /tmp/{name}')
    lab.wait(f'{label} offered too', lambda: lab.offered(recipient, name))
    other = 'b' if home == 'a' else 'a'
    receiving = Link(lab, home, 'http-proxy') if lab.lab['gateways'] else Link(lab, other, 'content-server')
    with Link(lab, home, 'content-server') as link:
        lab.command(recipient, f'fd-accept {message}')
        lab.check(f'{label} the connection breaks in the middle', receiving.cut(link, 8443))
        lab.wait(f'{label} {recipient} is told that the download failed', lambda: lab.logged(
            recipient, 'mcdata_file_download_failed'))  # fmt: skip
    lab.check(f'{label} no part of the file is kept in system {other}', not lab.stored(other)[name]['fetched'])
    lab.check(f'{label} nor by {recipient}', lab.offered(recipient, name).get('state') != 'downloaded')
    lab.command(recipient, f'fd-accept {message}')
    downloaded(lab, f'{label} asked for again:', recipient, name, digest)


# ------------------------------------------------------------------------------
def over_msrp(lab, label, sender, recipient, home):
    """At the limit, and the connection between the systems cut."""
    size = largest(lab)
    name, _ = lab.make_file(sender, label, size)
    send = f'fd-media mandatory completed {lab.ids[recipient]} /tmp/{name}'
    ended = lambda: not any(lab.data(user, 'media_session') for user in (sender, recipient))  # noqa: E731
    lab.command(sender, send)
    lab.wait(f'{label} {recipient} has {size} bytes over the media plane, unchanged',
             lambda: media_file(lab, recipient, name).get('hash_verified'), 60)  # fmt: skip
    lab.wait(f'{label} the session ends', ended, 40)

    name, _ = lab.make_file(sender, label, size)
    send = f'fd-media mandatory completed {lab.ids[recipient]} /tmp/{name}'
    beyond = Link(lab, home, 'mcdata-gateway') if lab.lab['gateways'] else Link(lab, 'b' if home == 'a' else 'a', 'mcdata-server')
    with Link(lab, home, 'mcdata-server') as link:
        lab.command(sender, send)
        lab.check(f'{label} the connection breaks in the middle',
                  beyond.cut(link, but=(5060, 5061)))
        lab.wait(f'{label} the session ends for both', ended, 60)
    lab.check(f'{label} {recipient} has no file', not media_file(lab, recipient, name).get('hash_verified'))
    message = lab.data(sender, 'media_result')['message_id']
    lab.check(f'{label} {sender} is not told that it arrived', COMPLETED not in lab.file_notices(sender, message, recipient))
    lab.command(sender, send)
    lab.wait(f'{label} sent again, it arrives', lambda: media_file(lab, recipient, name).get('hash_verified'), 60)
    lab.wait(f'{label} {sender} is told so', lambda: COMPLETED in lab.file_notices(
        sender, lab.data(sender, 'media_result')['message_id'], recipient))  # fmt: skip
    lab.wait(f'{label} the session ends', ended, 40)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order; the second user of each system may send files of any size one-to-one."""
    lab.ready()
    for label, sender, recipient, home in (('IDL-01', 'carol', 'bob', 'a'), ('IDL-02', 'dave', 'alice', 'b')):
        over_http(lab, label, sender, recipient, home)
    for label, sender, recipient, home in (('IDL-03', 'carol', 'bob', 'a'), ('IDL-04', 'dave', 'alice', 'b')):
        over_msrp(lab, label, sender, recipient, home)
    lab.check('IDL-05 the clients of both systems are in service', all(lab.data(user, 'authorized') for user in USERS))


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-large', __doc__).run(body)
