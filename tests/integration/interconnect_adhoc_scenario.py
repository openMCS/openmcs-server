#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Ad hoc group calls and emergency alerts over two interconnected systems, in a lab of tools/interconnect-lab.py.

Specifications: TS 24.379 clauses 12.1A.3, 17.3.5.2.1, 17.3.6.1, 17.3.6.2, 17.4.2.2, 17.4.4.1.1, 17.4.5.1.1, 17.4.6.1
and 17.4.6.2; TS 33.180 clause 5.7.
"""

import json
import subprocess

from interconnect_lab import InterconnectLab, USERS

A, B = 'sip:shared@a.test', 'sip:shared@b.test'


# ------------------------------------------------------------------------------
def server_events(lab, system, name):
    """The events of a name that a system's server of the lab's service has logged."""
    log = subprocess.run([*lab.compose(system), 'logs', '--no-log-prefix', f'{lab.service}-server'],
                         capture_output=True, text=True)  # fmt: skip
    return [json.loads(line) for line in log.stdout.splitlines() if line.startswith('{') and f'"event":"{name}"' in line]


# ------------------------------------------------------------------------------
def active(lab, users):
    """These users are in a call, and nobody else."""
    return all(lab.status(user).get('call_state') == ('active' if user in users else 'idle') for user in lab.users)


# ------------------------------------------------------------------------------
def on(lab, group, *users):
    """The users select the group and are affiliated to it."""
    for user in users:
        if lab.status(user).get('group_id') != group:
            lab.command(user, f'group {group}')
    lab.wait(f'{", ".join(users)} affiliated to {group}',
             lambda: all(lab.status(user).get('group_id') == group and lab.status(user).get('affiliated')
                         for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def by_criteria(lab, label, caller, group, first, second):
    """A call by criteria naming a group of the other system: that system names its users, follows their affiliations
    during the call (clauses 17.4.6.1, 17.3.6.1 and 17.3.5.2.1) and stops at the end (clause 17.4.6.2)."""
    other = USERS[first][0]
    stopped = len(server_events(lab, other, 'adhoc_criteria_stopped'))
    lab.command(caller, f'adhoc criteria affiliated:{group}')
    lab.wait(f'{label} {first}, affiliated to {group}, is called by {caller}', lambda: active(lab, (caller, first)))
    lab.speech(label, caller, [first])
    lab.speech(label, first, [caller], 'bravo.wav')
    on(lab, group, second)
    lab.wait(f'{label} {second}, affiliated during the call, is called', lambda: active(lab, (caller, first, second)))
    lab.speech(label, second, [caller, first])
    lab.command(second, 'deaffiliate')
    lab.wait(f'{label} {second}, no longer affiliated, is released', lambda: active(lab, (caller, first)))
    lab.command(caller, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)
    lab.wait(f'{label} the other system stops determining its users',
             lambda: len(server_events(lab, other, 'adhoc_criteria_stopped')) == stopped + 1)  # fmt: skip


# ------------------------------------------------------------------------------
def refused(lab, label, caller, group):
    """The other system does not say who is affiliated to a group of its own users only: 403 with warning 187."""
    lab.command(caller, f'adhoc criteria affiliated:{group}')
    lab.wait(f'{label} the users of {group} are not named', lambda: '403' in (lab.status(caller).get('last_error') or '')
             and lab.status(caller).get('call_state') == 'idle')  # fmt: skip
    lab.check(f'{label} the refusal is the other system\'s', bool(server_events(lab, 'b', 'adhoc_criteria_refused')))


# ------------------------------------------------------------------------------
def modified(lab, label, caller, partner, others):
    """A partner's user in the call changes its participants (clause 17.4.5.1.1), leaves and returns (17.4.4.1.1)."""
    first, second = others
    lab.command(caller, f'adhoc {lab.ids[partner]} {lab.ids[first]}')
    lab.wait(f'{label} call of {caller}, {partner} and {first}', lambda: active(lab, (caller, partner, first)))
    lab.command(partner, f'adhoc-modify add {lab.ids[second]} remove {lab.ids[first]}')
    lab.wait(f'{label} {partner} adds {second} and removes {first}', lambda: active(lab, (caller, partner, second)))
    lab.speech(label, second, [caller, partner])
    lab.command(partner, 'hangup')
    lab.wait(f'{label} {partner} leaves', lambda: active(lab, (caller, second)))
    lab.command(partner, 'rejoin')
    lab.wait(f'{label} {partner} returns by the session identity', lambda: active(lab, (caller, partner, second)))
    lab.speech(label, partner, [caller, second], 'bravo.wav')
    lab.command(caller, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def alerts(lab, label, caller, colleague, partner, group):
    """An ad hoc group emergency alert to users of both systems (clause 12.1A.3.3): acknowledged, its participants told
    to those allowed to know, a call on its group by the partner's user, and its cancellation by that user."""

    def received(user, alert):
        return alert in (lab.status(user).get('received_adhoc_alerts') or {})

    system = USERS[caller][0]
    on(lab, group, colleague, partner)
    lab.command(caller, f'adhoc-alert affiliated:{group}')
    lab.wait(f'{label} alert of {caller} confirmed',
             lambda: lab.status(caller).get('adhoc_alert_state', '').startswith('AH-MEA 3'))  # fmt: skip
    alert = lab.status(caller)['adhoc_alert_group']
    lab.wait(f'{label} {colleague} and {partner} alerted', lambda: received(colleague, alert) and received(partner, alert))
    lab.wait(f'{label} both acknowledge, and all are told the participants',
             lambda: {event['user_id'] for event in server_events(lab, system, 'adhoc_alert_participants_sent')
                      if event['group_id'] == alert} >= {lab.ids[user] for user in (caller, colleague, partner)})  # fmt: skip
    lab.command(partner, 'adhoc emergency alert-group')
    lab.wait(f'{label} emergency call of {partner} on the alert\'s group',
             lambda: active(lab, (caller, colleague, partner)))  # fmt: skip
    lab.speech(label, partner, [caller, colleague])
    lab.command(partner, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)
    lab.command(partner, f'adhoc-alert cancel {lab.ids[caller]} {alert}')
    lab.wait(f'{label} alert cancelled by {partner}', lambda: not received(colleague, alert) and not received(partner, alert)
             and not lab.role_status(system, 'mcptt-server').get('adhoc_alerts'))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for user in ('alice', 'carol', 'bob', 'dave'):
        lab.command(user, 'answer-mode auto')
    own = lab.status('dave')['group_id']
    on(lab, B, 'bob')
    by_criteria(lab, 'ICA-01', 'alice', B, 'bob', 'dave')
    refused(lab, 'ICA-02', 'alice', own)
    on(lab, A, 'alice')
    by_criteria(lab, 'ICA-03', 'bob', A, 'alice', 'carol')
    modified(lab, 'ICA-04', 'alice', 'bob', ('carol', 'dave'))
    alerts(lab, 'ICA-05', 'alice', 'carol', 'bob', B)
    on(lab, B, 'alice')
    alerts(lab, 'ICA-06', 'dave', 'bob', 'carol', A)


if __name__ == '__main__':
    InterconnectLab('interconnect-adhoc', __doc__).run(body)
