#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Calls between two interconnected systems over pre-established sessions, in a lab of tools/interconnect-lab.py
prepared with --pre-established: private calls (protected in a protected lab, where the caller's client is redirected to
the KMS of the called user), ambient listening calls (keyed likewise) and ad hoc group calls.

Specifications: TS 24.379 clauses 8, 11.1.1.3.1.2, 11.1.1.3.2, 11.1.6.2.2, 17.3.2.2.1 and 17.3.3.2.1; TS 33.180 clause 5.3.
"""

from interconnect_adhoc_scenario import active, server_events
from interconnect_lab import InterconnectLab, USERS


# The users with a pre-established session.
SESSIONS = ('alice', 'bob')


# ------------------------------------------------------------------------------
def established(lab, user):
    """The user has a pre-established session."""
    return (lab.status(user).get('pre_session') or {}).get('state') == 'established'


# ------------------------------------------------------------------------------
def prepared(lab, label, *users):
    """The users have a pre-established session, a new one where a call replaced it."""
    for user in users:
        if not established(lab, user):
            lab.command(user, 'pre-establish')
            lab.wait(f'{label} {user} has a pre-established session', lambda user=user: established(lab, user))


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
def ambient(lab, label, caller, other, kind):
    """An ambient listening call of the caller over the session: remote, the caller listens; local, the other does."""
    talker, listener = (caller, other) if kind == 'local' else (other, caller)
    # A call that is answered by itself replaced the session of the one called (clause 6.3.2.2.6.3).
    prepared(lab, label, caller, *((other,) if other in SESSIONS else ()))
    system = USERS[caller][0]
    accepted = len(server_events(lab, system, 'pre_session_refer_accepted'))
    before = lab.status(listener).get('received_packets', 0)
    lab.command(caller, f'ambient {kind} {lab.ids[other]}')
    lab.wait(f'{label} {listener} listens to {talker}', lambda: active(lab, (listener,))
             and lab.status(listener).get('received_packets', 0) >= before + 50)  # fmt: skip
    lab.check(f'{label} {talker} is not shown the call', lab.status(talker).get('call_state') == 'idle')
    lab.check(f'{label} the call is over the session',
              len(server_events(lab, system, 'pre_session_refer_accepted')) > accepted)  # fmt: skip
    lab.command(caller, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)
    lab.wait(f'{label} {caller} keeps the session', lambda: established(lab, caller))


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    users = ('alice', 'carol', 'bob', 'dave')
    for user in users:
        lab.command(user, 'answer-mode auto')
    prepared(lab, 'IPE-01', *SESSIONS)
    for label, caller, partner, colleague, second in (('IPE-02', 'alice', 'dave', 'carol', 'bob'),
                                                      ('IPE-03', 'bob', 'carol', 'dave', 'alice')):  # fmt: skip
        ids = lab.ids
        over_session(lab, f'{label} private:', caller, (partner,), f'private {ids[partner]} auto', 'hangup')
        # The called user has a session as well.
        over_session(lab, f'{label} both:', caller, (second,), f'private {ids[second]} auto', 'hangup')
        over_session(lab, f'{label} ad hoc:', caller, (partner, second, colleague),
                     f'adhoc {ids[partner]} {ids[second]} {ids[colleague]}', 'adhoc-release')  # fmt: skip
    for user in users:
        lab.command(user, 'ambient-source /artifacts/speech/alpha.wav')
    for label, caller, partner, second in (('IPE-04', 'alice', 'dave', 'bob'), ('IPE-05', 'bob', 'carol', 'alice')):
        for kind in ('remote', 'local'):
            ambient(lab, f'{label} {kind}:', caller, partner, kind)
            ambient(lab, f'{label} {kind}, both:', caller, second, kind)
    # Within one system: the call replaces the session of the one listened to.
    for caller, second in (('carol', 'alice'), ('dave', 'bob')):
        prepared(lab, 'IPE-06', second)
        before = lab.status(caller).get('received_packets', 0)
        lab.command(caller, f'ambient remote {lab.ids[second]}')
        lab.wait(f'IPE-06 {caller} listens to {second}', lambda: active(lab, (caller,))  # noqa: B023
                 and lab.status(caller).get('received_packets', 0) >= before + 50)  # noqa: B023  # fmt: skip
        lab.command(caller, 'hangup')
        lab.wait('IPE-06 released', lab.idle, 30)


if __name__ == '__main__':
    InterconnectLab('interconnect-pre-established', __doc__).run(body)
