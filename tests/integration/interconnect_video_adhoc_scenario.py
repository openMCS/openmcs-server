#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCVideo ad hoc group calls and emergency alerts over two interconnected systems, in a lab of tools/interconnect-lab.py
prepare ... --mcvideo.

Specifications: TS 24.281 clauses 12.1A.3, 22.2.2.1.1, 22.3.5.2.1, 22.3.6.1, 22.3.6.2, 22.4.2.2, 22.4.4.1.1, 22.4.5.1.1, 22.4.6.1
and 22.4.6.2.
"""

import json
import subprocess

from interconnect_lab import USERS, InterconnectVideoLab

A, B = 'sip:shared@a.test', 'sip:shared@b.test'


# ------------------------------------------------------------------------------
def server_events(lab, system, name):
    """The events of a name that a system's MCVideo server has logged."""
    log = subprocess.run([*lab.compose(system), 'logs', '--no-log-prefix', 'mcvideo-server'], capture_output=True, text=True)
    return [json.loads(line) for line in log.stdout.splitlines() if line.startswith('{') and f'"event":"{name}"' in line]


# ------------------------------------------------------------------------------
def in_call(lab, *users):
    """These users are in a call, and nobody else."""
    return all((lab.video(user, 'call_state', 'idle') == 'active') is (user in users) for user in lab.users)


# ------------------------------------------------------------------------------
def on(lab, group, *users):
    """The users select the group and are affiliated to it."""
    for user in users:
        lab.command(user, f'mcvideo-group {group} affiliate')
    lab.wait(f'{", ".join(users)} affiliated to {group}',
             lambda: all(lab.video(user, 'selected_group') == group and group in lab.video(user, 'affiliations', [])
                         for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def off(lab, group, *users):
    """The users are not affiliated to the group."""
    for user in users:
        if group in lab.video(user, 'affiliations', []):
            lab.command(user, f'mcvideo-deaffiliate {group}')
    lab.wait(f'{", ".join(users)} not affiliated to {group}',
             lambda: not any(group in lab.video(user, 'affiliations', []) for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def by_criteria(lab, label, caller, group, first, second):
    """A call by criteria naming a group of the other system: that system names its users, follows their affiliations
    during the call (clauses 22.4.6.1, 22.3.6.1 and 22.3.5.2.1) and stops at the end (clause 22.4.6.2)."""
    other = USERS[first][0]
    stopped = len(server_events(lab, other, 'adhoc_criteria_stopped'))
    lab.command(caller, f'mcvideo-adhoc criteria affiliated:{group}')
    lab.wait(f'{label} {first}, affiliated to {group}, is called by {caller}', lambda: in_call(lab, caller, first))
    lab.pictures(label, caller, [first])
    lab.pictures(label, first, [caller])
    on(lab, group, second)
    lab.wait(f'{label} {second}, affiliated during the call, is called', lambda: in_call(lab, caller, first, second))
    lab.pictures(label, second, [caller, first])
    lab.command(second, f'mcvideo-deaffiliate {group}')
    lab.wait(f'{label} {second}, no longer affiliated, is released', lambda: in_call(lab, caller, first))
    lab.hang_up(label, *lab.users)  # the call goes on without its caller (clause 6.3.8.1 item 3)
    lab.wait(f'{label} the other system stops determining its users',
             lambda: len(server_events(lab, other, 'adhoc_criteria_stopped')) == stopped + 1)  # fmt: skip


# ------------------------------------------------------------------------------
def modified(lab, label, caller, partner, others):
    """A partner's user in the call changes its participants (clause 22.4.5.1.1), leaves and returns (22.4.4.1.1)."""
    first, second = others
    lab.command(caller, f'mcvideo-adhoc {lab.ids[partner]} {lab.ids[first]}')
    lab.wait(f'{label} call of {caller}, {partner} and {first}', lambda: in_call(lab, caller, partner, first))
    lab.command(partner, f'mcvideo-adhoc-modify add {lab.ids[second]} remove {lab.ids[first]}')
    lab.wait(f'{label} {partner} adds {second} and removes {first}', lambda: in_call(lab, caller, partner, second))
    lab.pictures(label, second, [caller, partner])
    lab.command(partner, 'mcvideo-hangup')
    lab.wait(f'{label} {partner} leaves', lambda: in_call(lab, caller, second))
    lab.command(partner, 'mcvideo-rejoin')
    lab.wait(f'{label} {partner} returns by the session identity', lambda: in_call(lab, caller, partner, second))
    lab.pictures(label, partner, [caller, second])
    lab.hang_up(label, *lab.users)


# ------------------------------------------------------------------------------
def alerts(lab, label, caller, colleague, partner, group, follower):
    """An ad hoc group emergency alert to users of both systems (clause 12.1A.3): acknowledged, its participants told to
    those allowed to know, and cancelled. The follower, one of the three, calls the alert's group first (clause 22.2.2.1.1
    steps 10 b) NOTE 1 and d) iv)); who leaves that call leaves the alert too."""

    def received(user, alert):
        return alert in (lab.video(user, 'received_adhoc_alerts') or {})

    system = USERS[caller][0]
    on(lab, group, colleague, partner)
    lab.command(caller, f'mcvideo-adhoc-alert affiliated:{group}')
    lab.wait(f'{label} alert of {caller} confirmed', lambda: lab.video(caller, 'adhoc_alert_state') == 3)
    alert = lab.video(caller, 'adhoc_alert_group')
    lab.wait(f'{label} {colleague} and {partner} alerted', lambda: received(colleague, alert) and received(partner, alert))
    lab.wait(f'{label} both acknowledge, and all are told the participants',
             lambda: {event['user_id'] for event in server_events(lab, system, 'adhoc_alert_participants_sent')
                      if event['group_id'] == alert} >= {lab.ids[user] for user in (caller, colleague, partner)})  # fmt: skip
    others = [user for user in (caller, colleague, partner) if user != follower]
    lab.command(follower, 'mcvideo-adhoc alert-group')
    lab.wait(f'{label} {follower} calls the alert\'s group', lambda: in_call(lab, follower, *others), 30)
    lab.check(f'{label} it is that group\'s call', all(lab.video(user, 'group') == alert for user in others))
    lab.pictures(label, follower, others)
    lab.hang_up(label, *lab.users)
    lab.command(caller, 'mcvideo-adhoc-alert cancel')
    lab.wait(f'{label} alert cancelled', lambda: not received(colleague, alert) and not received(partner, alert)
             and not lab.role_status(system, 'mcvideo-server').get('adhoc_alerts'))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for group in (A, B):
        off(lab, group, 'alice', 'carol', 'bob', 'dave')
    on(lab, B, 'bob')
    by_criteria(lab, 'IVA-01', 'alice', B, 'bob', 'dave')
    # A group of the other system's users only: that system does not say who is affiliated to it.
    lab.refused('IVA-02 the users of a group of system b alone are not named', 'alice',
                'mcvideo-adhoc criteria affiliated:sip:operations@b.test', 403)  # fmt: skip
    lab.check('IVA-02 the refusal is the other system\'s', bool(server_events(lab, 'b', 'adhoc_criteria_refused')))
    on(lab, A, 'alice')
    by_criteria(lab, 'IVA-03', 'bob', A, 'alice', 'carol')
    modified(lab, 'IVA-04', 'alice', 'bob', ('carol', 'dave'))
    modified(lab, 'IVA-05', 'dave', 'carol', ('bob', 'alice'))
    alerts(lab, 'IVA-06', 'alice', 'carol', 'bob', B, 'bob')
    off(lab, A, 'alice')
    alerts(lab, 'IVA-07', 'dave', 'bob', 'carol', A, 'carol')
    alerts(lab, 'IVA-08', 'alice', 'carol', 'bob', B, 'alice')


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-adhoc', __doc__).run(body)
