#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The MCData gateway servers between two interconnected systems (tools/interconnect-lab.py prepare --gateways --mcdata
...), as interconnect_gateway_scenario.py checks those of MCPTT: who may reach a gateway, the local policy of each side,
and the topology hiding, in MSRP and in the links to files too.

Specifications: TS 24.282 V19.7.0 clause 6.8, TS 24.582 V19.0.0, TS 33.180 V19.4.0 clause 11.1.3 (Rel-19).
"""

import json

from interconnect_gateway_scenario import checks
from interconnect_lab import InterconnectDataLab, USERS


# ------------------------------------------------------------------------------
def exchange(lab, label):
    """In both directions a message over the signalling plane and one over the media plane, a file over HTTP and one over
    the media plane, and IP connectivity."""
    for sender, recipient in (('alice', 'bob'), ('bob', 'alice')):
        text = lab.unique(label)
        lab.send(f'{label} {sender} sends {recipient} a message', sender, f'sds delivery {lab.ids[recipient]} {text}')
        lab.wait(f'{label} {recipient} has it', lambda: lab.inbox(recipient, text))
        text = lab.unique(label)
        lab.send_media(f'{label} and one over the media plane', sender, lab.ids[recipient], text)
        lab.wait(f'{label} {recipient} has it', lambda: lab.media_received(recipient, text))
        lab.wait(f'{label} the session ends', lambda: (lab.data(sender, 'media_result') or {}).get('state') == 'delivered')

        name, _ = lab.make_file(sender, label, 200)
        lab.send_file(f'{label} {sender} sends {recipient} a file', sender,
                      f'fd-send mandatory completed {lab.ids[recipient]} /tmp/{name}')  # fmt: skip
        lab.wait(f'{label} {recipient} has it', lambda: lab.offered(recipient, name).get('state') == 'downloaded')
        name, _ = lab.make_file(sender, label, 200)
        lab.command(sender, f'fd-media mandatory {lab.ids[recipient]} /tmp/{name}')
        lab.wait(f'{label} and one over the media plane', lambda: any(
            entry.get('name') == name and entry.get('state') == 'received' for entry in lab.data(recipient, 'media_files') or []), 40)
        lab.wait(f'{label} the session ends', lambda: not lab.data(sender, 'media_session'), 40)

        def state(user):
            return (lab.data(user, 'ipconn') or {}).get('state')

        system, role = USERS[recipient]
        config = json.loads((lab.directory / system / f'generated/{role}.json').read_text())
        address = config['mcdata']['ipconn']['address']
        lab.command(sender, f'ipcon {lab.ids[recipient]}')
        lab.wait(f'{label} {sender} opens a tunnel with {recipient}', lambda: state(sender) == state(recipient) == 'open')
        lab.command(sender, f'ipcon-ping {address} 5 1200')
        lab.wait(f'{label} IP traffic, answered', lambda: sum(
            entry['from'] == address for entry in lab.data(sender, 'ipconn_pings') or []) >= 5)
        lab.command(sender, 'ipcon close')
        lab.wait(f'{label} the tunnel ends', lambda: 'open' not in (state(sender), state(recipient)))


# ------------------------------------------------------------------------------
def refused(lab, label, code, warning):
    """A message of alice to bob over the media plane is refused so."""
    lab.send_media(label, 'alice', lab.ids['bob'], 'refused', code, warning)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    checks(lab, 'IDW', exchange, refused, [('MSRP session', r'msrps?://[^/\s]+/([^;\s]+);tcp')])
    if lab.lab['protected']:
        for system in ('a', 'b'):
            status = lab.role_status(system, 'mcdata-gateway')
            lab.check(f'IDW-08 {system}: the MCData signalling changes keys (opened {status["signalling_opened"]}, sealed '
                      f'{status["signalling_sealed"]})', status['signalling_opened'] and status['signalling_sealed'])  # fmt: skip


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-gateway', __doc__).run(body)
