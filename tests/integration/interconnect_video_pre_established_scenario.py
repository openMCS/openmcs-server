#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCVideo calls between two interconnected systems over pre-established sessions, in a lab of tools/interconnect-lab.py
prepared with --mcvideo --pre-established: ad hoc group calls and ambient viewing calls (in a protected lab
the caller's client is redirected to the KMS of the called user).

Specifications: TS 24.281 clauses 8, 6.2.3.1.1, 15.2.2.1 and 22.2.2.2.1; TS 33.180 clauses 5.2.8.2.5 and 5.3.
"""

from interconnect_adhoc_scenario import server_events
from interconnect_lab import USERS, InterconnectVideoLab


# The users with a pre-established session.
SESSIONS = ('alice', 'bob')


# ------------------------------------------------------------------------------
def established(lab, user):
    """The user has a pre-established session that no call uses."""
    session = lab.video(user, 'pre_session') or {}
    return session.get('state') == 'established' and not session.get('in_use')


# ------------------------------------------------------------------------------
def prepared(lab, label, *users):
    """The users have a pre-established session, a new one where a call replaced it."""
    for user in users:
        if not lab.video(user, 'pre_session'):
            lab.command(user, 'mcvideo-pre-establish')
        lab.wait(f'{label} {user} has a pre-established session', lambda user=user: established(lab, user))


# ------------------------------------------------------------------------------
def over_session(lab, label, caller, others, command, leaving):
    """A call of the caller over the session, with video both ways; the session is there afterwards."""
    prepared(lab, label, caller, *(user for user in others if user in SESSIONS))
    system = USERS[caller][0]
    accepted = len(server_events(lab, system, 'pre_session_refer_accepted'))
    lab.command(caller, command)
    lab.wait(f'{label} active', lambda: lab.active(caller, *others), 30)
    lab.pictures(label, caller, list(others))
    lab.pictures(label, others[0], [caller, *others[1:]])
    lab.check(f'{label} the call is over the session',
              len(server_events(lab, system, 'pre_session_refer_accepted')) > accepted)  # fmt: skip
    lab.hang_up(label, *leaving)
    lab.wait(f'{label} {caller} keeps the session', lambda: established(lab, caller))


# ------------------------------------------------------------------------------
def viewing(lab, label, caller, other, kind):
    """An ambient viewing call of the caller over the session: remote, the caller views; local, the other does."""
    sender, viewer = (caller, other) if kind == 'local' else (other, caller)
    # A call that is answered by itself replaced the session of the one called.
    prepared(lab, label, caller, *((other,) if other in SESSIONS else ()))
    system = USERS[caller][0]
    accepted = len(server_events(lab, system, 'pre_session_refer_accepted'))
    lab.command(caller, f'mcvideo-ambient {lab.ids[other]} {kind}')
    lab.wait(f'{label} active', lambda: lab.active(sender, viewer))
    lab.pictures(label, sender, [viewer], ask=False, end=False)
    # A call redirected to the KMS of the called user takes a second request.
    lab.check(f'{label} the call is over the session',
              len(server_events(lab, system, 'pre_session_refer_accepted')) > accepted)  # fmt: skip
    lab.hang_up(label, caller)
    lab.wait(f'{label} {caller} keeps the session', lambda: established(lab, caller))


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    ids = lab.ids
    for label, caller, partner, colleague, second in (('IVE-04', 'alice', 'dave', 'carol', 'bob'),
                                                      ('IVE-05', 'bob', 'carol', 'dave', 'alice')):  # fmt: skip
        # The call goes on without its initiator (clause 6.3.8.1): all leave it.
        over_session(lab, f'{label} ad hoc:', caller, (partner, second, colleague),
                     f'mcvideo-adhoc {ids[partner]} {ids[second]} {ids[colleague]}', lab.users)  # fmt: skip
    for label, caller, partner, second in (('IVE-01', 'alice', 'dave', 'bob'), ('IVE-02', 'bob', 'carol', 'alice')):
        for kind in ('remote', 'local'):
            viewing(lab, f'{label} {kind}:', caller, partner, kind)
            viewing(lab, f'{label} {kind}, both:', caller, second, kind)
    # The caller has no session: the call replaces that of the one viewed.
    prepared(lab, 'IVE-03', 'bob')
    lab.command('carol', f'mcvideo-ambient {lab.ids["bob"]} remote')
    lab.wait('IVE-03 active', lambda: lab.active('carol', 'bob'))
    lab.pictures('IVE-03', 'bob', ['carol'], ask=False, end=False)
    lab.hang_up('IVE-03', 'carol')


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-pre-established', __doc__).run(body)
