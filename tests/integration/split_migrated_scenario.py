#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The caller of an ad hoc group call is told that an invited user has migrated, the caller being served by another
server than the one that controls the call.

The lab (prepare-prearranged-test.py --split-migrated --mcvideo --adhoc, also protected): mcptt-server and
mcvideo-server control the calls and serve client-b and client-d; the participating servers mcptt-part-1 and
mcvideo-part-1 serve client-a and client-c. The user of client-d has migrated; client-b's ID stands for the user's ID in
the partner system, so that one system is enough. In each service client-a calls client-c and that user:
  - SM-01 (MCPTT) and SM-03 (MCVideo) the user is invited by the other ID (TS 24.379 clause 17.4.2.1.1, TS 24.281 clause
    22.4.2.1.1, step 1);
  - SM-02 and SM-04 the caller is told, by the SIP MESSAGE of step 2 through the participating server, both IDs and the
    ad hoc group; client-b, whom the message does not concern, and client-c are told nothing.
interconnect_migration_scenario.py has the migration itself, with two systems.

Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19).
"""

import json
import subprocess
import sys

from group_lab import GroupLab
from lab_wait import holds

CLIENTS = ['client-a', 'client-b', 'client-c']


# ------------------------------------------------------------------------------
def told(lab, service, role, key):
    """What the role was told of migrated users in this service."""
    return lab.status(role).get(('mcvideo_' if service == 'mcvideo' else '') + key) or []


# ------------------------------------------------------------------------------
def servers_told(lab, service):
    """The server that each message to a caller was sent through, in the controlling server's log."""
    log = subprocess.run([*lab.cli, 'logs', '--no-log-prefix', f'{service}-server'], capture_output=True, text=True, timeout=60)
    events = [json.loads(line) for line in log.stdout.splitlines() if '"event":"adhoc_caller_redirected"' in line]
    return [event['server'] for event in events]


# ------------------------------------------------------------------------------
def call(lab, service, labels, words):
    """client-a's ad hoc group call to client-c and the migrated user of client-d."""
    ids = {role: config[service]['user_id'] for role, config in lab.configs.items()}
    state = 'mcvideo_call_state' if service == 'mcvideo' else 'call_state'
    lab.command('client-a', f'{words["call"]} {ids["client-c"]} {ids["client-d"]}')
    lab.wait(f'{labels[0]} the migrated user is called by the ID in the partner system',
             lambda: lab.all(CLIENTS, **{state: 'active'}))  # fmt: skip
    lab.wait(f'{labels[1]} the caller is told both IDs through the other server',
             lambda: [(one.get('primary_id'), one.get('partner_id')) for one in told(lab, service, 'client-a', 'adhoc_redirections')]
             == [(ids['client-d'], ids['client-b'])])  # fmt: skip
    lab.check(f'{labels[1]} the message went through {service}-part-1', servers_told(lab, service) == [f'{service}-part-1'])
    lab.check(f'{labels[1]} nobody else is told, and the caller once',
              holds(lambda: len(told(lab, service, 'client-a', 'adhoc_redirections')) == 1
                    and not any(told(lab, service, role, 'adhoc_redirections') for role in CLIENTS[1:]), 3))  # fmt: skip
    for role in CLIENTS:
        if lab.status(role).get(state) == 'active':
            lab.command(role, words['end'])
    lab.wait(f'{labels[1]} the call ends', lambda: lab.all(CLIENTS, **{state: 'idle'}))


# ------------------------------------------------------------------------------
def scenario(lab):
    """The checks in order."""
    lab.wait('three clients authorised for both services',
             lambda: lab.all(CLIENTS, authorized=True, affiliated=True, mcvideo_authorized=True), 120)  # fmt: skip
    call(lab, 'mcptt', ('SM-01', 'SM-02'), dict(call='adhoc', end='hangup'))
    call(lab, 'mcvideo', ('SM-03', 'SM-04'), dict(call='mcvideo-adhoc', end='mcvideo-hangup'))


if __name__ == '__main__':
    sys.exit(GroupLab('split-migrated', __doc__).run(scenario))
