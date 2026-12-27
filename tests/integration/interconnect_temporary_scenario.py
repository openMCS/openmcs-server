#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Temporary groups of a group of each of two interconnected systems, in a lab of tools/interconnect-lab.py: formed by
the GMS of the user who asks, with the GMS of the other system.

Specifications: TS 24.481 clauses 6.3.14.3 and 6.3.15.3; TS 24.379 clauses 10.1.1.4.1.2, 10.1.1.5.2.2 and 10.1.1.5.5;
TS 33.180 clause 11.1.2.2.
"""

import subprocess
import time

from interconnect_lab import InterconnectLab, USERS
from interconnect_regroup_scenario import OPERATIONS, gone, in_call, released, select


# ------------------------------------------------------------------------------
def temporary(system, number):
    """The identity of a temporary group formed in a system."""
    return f'sip:temporary-{number}@{system}.test'


# ------------------------------------------------------------------------------
def xcap(lab, label, user, text, status):
    """The user's group management request is answered with this status."""
    before = (lab.status(user).get('xcap_last') or {}).get('seq', 0)
    lab.command(user, text)
    last = lambda: lab.status(user).get('xcap_last') or {}
    lab.wait(f'{label} {user} is answered {status}', lambda: last().get('seq', 0) > before and last().get('status') == status)


# ------------------------------------------------------------------------------
def form(lab, label, user, number, groups, status=200, kind=''):
    """The user asks for a temporary group of these groups; kind: chat for a chat group."""
    identity = temporary(USERS[user][0], number)
    options = f' {kind}' * bool(kind) + ' protected' * bool(lab.lab['protected'])
    xcap(lab, label, user, f'temporary-create temporary-{number} {identity} {",".join(groups)}{options}', status)
    return identity


# ------------------------------------------------------------------------------
def marked(lab):
    """The groups each system has regrouped."""
    return {system: lab.role_status(system, 'mcptt-server').get('regrouped_groups') or {} for system in 'ab'}


# ------------------------------------------------------------------------------
def formed(lab, label, identity, users):
    """Both systems have the temporary group, and its members are told."""
    lab.wait(f'{label} both systems have their group regrouped',
             lambda: marked(lab) == {system: {OPERATIONS[system]: identity} for system in 'ab'}, 30)  # fmt: skip
    lab.wait(f'{label} the members are told',
             lambda: all(identity in (lab.status(user).get('regroups') or {}) for user in users))  # fmt: skip


# ------------------------------------------------------------------------------
def apart(lab, label):
    """The users are back in the groups of their systems, which carry calls of their own."""
    lab.wait(f'{label} no group is regrouped', lambda: not any(marked(lab).values()), 60)
    select(lab, label, {user: OPERATIONS[USERS[user][0]] for user in lab.users})


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    apart(lab, 'ITG-01')
    first = form(lab, 'ITG-01', 'alice', 1, both)
    formed(lab, 'ITG-01', first, everyone)
    select(lab, 'ITG-02', dict.fromkeys(everyone, first))
    lab.command('alice', 'call')
    lab.wait('ITG-02 a call of alice reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.speech('ITG-02', 'alice', ['bob', 'dave', 'carol'])
    lab.speech('ITG-02', 'dave', ['alice', 'bob', 'erin'], 'bravo.wav')
    released(lab, 'ITG-02')
    lab.command('bob', 'call')
    lab.wait('ITG-03 a call of bob reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.speech('ITG-03', 'bob', ['alice', 'dave'])
    xcap(lab, 'ITG-04', 'alice', 'temporary-delete temporary-1', 200)
    lab.wait('ITG-04 neither system nor any user has the temporary group', lambda: gone(lab, first), 30)
    lab.wait('ITG-04 its call is released', lab.idle, 30)
    apart(lab, 'ITG-04')
    # A group is in one temporary group at a time: the partner's refusal leaves nothing behind.
    own = form(lab, 'ITG-05', 'bob', 2, [OPERATIONS['b']])
    lab.wait('ITG-05 the group of system b is regrouped', lambda: marked(lab)['b'] == {OPERATIONS['b']: own}, 30)
    form(lab, 'ITG-05', 'alice', 3, both, 403)
    xcap(lab, 'ITG-05', 'bob', 'temporary-delete temporary-2', 200)
    apart(lab, 'ITG-05')
    lab.command('carol', 'call')
    lab.wait('ITG-05 a call in system a', lambda: in_call(lab, ['alice', 'carol']))
    released(lab, 'ITG-05')
    # From system b, and dissolved while the GMS of system a is away: its group is freed later.
    second = form(lab, 'ITG-06', 'bob', 4, both)
    formed(lab, 'ITG-06', second, everyone)
    select(lab, 'ITG-06', dict.fromkeys(everyone, second))
    lab.command('carol', 'call')
    lab.wait('ITG-06 a call of carol reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.speech('ITG-06', 'carol', ['bob', 'alice', 'frank'])
    released(lab, 'ITG-06')
    subprocess.run([*lab.compose('a'), 'stop', '-t', '1', 'gms'], check=True, capture_output=True)
    xcap(lab, 'ITG-07', 'bob', 'temporary-delete temporary-4', 200)
    lab.wait('ITG-07 system b has its group back', lambda: not marked(lab)['b'], 30)
    time.sleep(1)
    lab.check('ITG-07 system a has not yet', OPERATIONS['a'] in marked(lab)['a'])
    subprocess.run([*lab.compose('a'), 'start', 'gms'], check=True, capture_output=True)
    lab.wait('ITG-07 nothing is left of the temporary group', lambda: gone(lab, second) and not any(marked(lab).values()), 60)


if __name__ == '__main__':
    InterconnectLab('interconnect-temporary', __doc__).run(body)
