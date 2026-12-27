#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Calls between two interconnected systems over pre-established sessions, in a lab of tools/interconnect-lab.py
prepared with --pre-established: private calls (protected in a protected lab, where the caller's client is redirected to
the KMS of the called user) and ad hoc group calls.

Specifications: TS 24.379 clauses 8, 11.1.1.3.1.2, 11.1.1.3.2, 17.3.2.2.1 and 17.3.3.2.1; TS 33.180 clause 5.3.
"""

from interconnect_adhoc_scenario import active, server_events
from interconnect_lab import InterconnectLab, USERS


# ------------------------------------------------------------------------------
def established(lab, user):
    """The user has a pre-established session."""
    return (lab.status(user).get('pre_session') or {}).get('state') == 'established'


# ------------------------------------------------------------------------------
def over_session(lab, label, caller, others, command, release):
    """A call of the caller, over the session, to users of whom some are in the other system."""
    system = USERS[caller][0]
    before = len(server_events(lab, system, 'pre_session_refer_accepted'))
    lab.command(caller, command)
    lab.wait(f'{label} {caller} calls {", ".join(others)}', lambda: active(lab, (caller, *others)))
    # A call redirected to the KMS of the called user takes a second request.
    lab.check(f'{label} the call is over the session',
              len(server_events(lab, system, 'pre_session_refer_accepted')) > before)  # fmt: skip
    lab.speech(label, caller, list(others))
    lab.speech(label, others[0], [caller], 'bravo.wav')
    lab.command(caller, release)
    lab.wait(f'{label} released', lab.idle, 30)
    lab.wait(f'{label} {caller} keeps the session', lambda: established(lab, caller))


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    users = ('alice', 'carol', 'bob', 'dave')
    for user in users:
        lab.command(user, 'answer-mode auto')
    for user in ('alice', 'bob'):
        lab.command(user, 'pre-establish')
        lab.wait(f'IPE-01 {user} has a pre-established session', lambda: established(lab, user))
    for label, caller, partner, colleague, second in (('IPE-02', 'alice', 'dave', 'carol', 'bob'),
                                                      ('IPE-03', 'bob', 'carol', 'dave', 'alice')):  # fmt: skip
        ids = lab.ids
        over_session(lab, f'{label} private:', caller, (partner,), f'private {ids[partner]} auto', 'hangup')
        # The called user has a session as well.
        over_session(lab, f'{label} both:', caller, (second,), f'private {ids[second]} auto', 'hangup')
        over_session(lab, f'{label} ad hoc:', caller, (partner, second, colleague),
                     f'adhoc {ids[partner]} {ids[second]} {ids[colleague]}', 'adhoc-release')  # fmt: skip


if __name__ == '__main__':
    InterconnectLab('interconnect-pre-established', __doc__).run(body)
