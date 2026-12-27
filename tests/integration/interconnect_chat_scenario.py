#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Chat group calls on regroups and temporary groups of two interconnected systems, in a lab of
tools/interconnect-lab.py: the users of each system join at their own system, whose non-controlling function takes part
in the temporary group session.

Specifications: TS 24.379 clauses 10.1.2.3.1.1, 10.1.2.4.1.1, 10.1.2.4.1.1A and 10.1.2.5.1.1 to 10.1.2.5.1.8; TS 24.380
clauses 6.3.4.8 and 6.5; TS 24.481 clause 6.3.14.3.
"""

from interconnect_lab import InterconnectLab, USERS
from interconnect_regroup_scenario import OF, OPERATIONS, create, gone, in_call, regroup, released, remove, select
from interconnect_temporary_scenario import apart, form, formed, xcap


# ------------------------------------------------------------------------------
def users_at(lab, system):
    """The users in the call a system runs."""
    ids = {value: user for user, value in lab.ids.items()}
    return {ids[one] for session in lab.sessions(system) for one in session.get('participants', []) if one in ids}


# ------------------------------------------------------------------------------
def joins(lab, label, user):
    """The user joins the chat group call at their own system."""
    lab.command(user, 'chat')
    lab.wait(f'{label} {user} joins at system {USERS[user][0]}',
             lambda: in_call(lab, [user]) and user in users_at(lab, USERS[user][0]))  # fmt: skip


# ------------------------------------------------------------------------------
def leaves(lab, label, user):
    """The user leaves the call."""
    lab.command(user, 'hangup')
    lab.wait(f'{label} {user} leaves', lambda: lab.status(user).get('call_state') == 'idle')


# ------------------------------------------------------------------------------
def listed(lab, user, others):
    """The participant list of the user's call names exactly these users."""
    ids = {lab.ids[one] for one in others}
    return {one for one in lab.status(user).get('conference_participants') or [] if one in lab.ids.values()} == ids


# ------------------------------------------------------------------------------
def linked(lab, system, group):
    """The other system's group takes part in the call this system controls."""
    return any((session.get('non_controlling_groups') or {}).get(group, {}).get('active')
               for session in lab.sessions(system))  # fmt: skip


# ------------------------------------------------------------------------------
def conversation(lab, label, group):
    """Users of both systems join one after the other, talk, leave and come back."""
    joins(lab, label, 'alice')
    lab.wait(f'{label} the group of system b takes part', lambda: linked(lab, 'a', OPERATIONS['b']))
    lab.check(f'{label} nobody is invited', not in_call(lab, ['bob']) and not in_call(lab, ['carol']))
    for user in ('bob', 'dave', 'carol'):
        joins(lab, label, user)
    lab.check(f'{label} nobody else is in the call', users_at(lab, 'a') == {'alice', 'carol'}
              and users_at(lab, 'b') == {'bob', 'dave'})  # fmt: skip
    lab.speech(label, 'alice', ['bob', 'dave', 'carol'])
    lab.speech(label, 'dave', ['alice', 'bob', 'carol'], 'bravo.wav')
    # The users of system a leave: those of system b are among themselves, and talk on when alice joins them.
    for user in ('carol', 'alice'):
        leaves(lab, f'{label} then', user)
    lab.wait(f'{label} system a has no call', lambda: not lab.sessions('a'))
    lab.check(f'{label} the call in system b goes on', in_call(lab, ['bob', 'dave']))
    lab.speech(f'{label} without system a', 'bob', ['dave'])
    lab.command('bob', 'ptt /artifacts/speech/alpha.wav')
    lab.wait(f'{label} bob talks', lambda: lab.status('bob').get('talking'))
    before = lab.status('alice').get('received_packets', 0)
    joins(lab, label, 'alice')
    lab.wait(f'{label} alice hears bob, who was talking',
             lambda: lab.status('alice').get('received_packets', 0) >= before + 20)  # fmt: skip
    lab.wait(f'{label} bob is done', lambda: not lab.status('bob').get('talking')
             and not lab.status('alice').get('talkers'))  # fmt: skip
    lab.speech(f'{label} again', 'alice', ['bob', 'dave'])
    lab.wait(f'{label} both sides know who is in the call',
             lambda: all(listed(lab, user, ('alice', 'bob', 'dave')) for user in ('alice', 'dave')))  # fmt: skip
    released(lab, label)
    # From the other system: the first to join is no user of the controlling system.
    joins(lab, f'{label} from b', 'bob')
    lab.wait(f'{label} from b system a controls the call', lambda: linked(lab, 'a', OPERATIONS['b']))
    joins(lab, f'{label} from b', 'erin')
    lab.speech(f'{label} from b', 'bob', ['erin'])
    lab.speech(f'{label} from b', 'erin', ['bob'], 'bravo.wav')


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    select(lab, 'ICH-01', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    first = regroup('a', 21)
    create(lab, 'ICH-01', 'alice', first, both, everyone, 'regroup-chat')
    select(lab, 'ICH-01', dict.fromkeys(everyone, first))
    conversation(lab, 'ICH-02', first)
    remove(lab, 'ICH-03', 'alice', first)
    lab.wait('ICH-03 the call on the regroup is released', lab.idle, 30)
    # A call that is running in system b joins the chat group call, and goes on after it.
    select(lab, 'ICH-04', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    lab.command('dave', 'call')
    lab.wait('ICH-04 a call in system b only', lambda: in_call(lab, OF['b']) and not in_call(lab, ['alice']))
    second = regroup('a', 22)
    create(lab, 'ICH-04', 'alice', second, both, everyone, 'regroup-chat')
    select(lab, 'ICH-04', dict.fromkeys(OF['a'], second))
    joins(lab, 'ICH-04', 'alice')
    lab.wait('ICH-04 the call of system b takes part', lambda: linked(lab, 'a', OPERATIONS['b']))
    lab.speech('ICH-04', 'alice', OF['b'])
    lab.speech('ICH-04', 'dave', ['alice', 'bob'], 'bravo.wav')
    remove(lab, 'ICH-04', 'alice', second)
    lab.wait('ICH-04 system a has no call', lambda: not lab.sessions('a') and not in_call(lab, ['alice']), 30)
    lab.check('ICH-04 the call in system b goes on', in_call(lab, OF['b']))
    lab.speech('ICH-04', 'bob', ['dave', 'frank'])
    released(lab, 'ICH-04')
    # A temporary group of the GMS.
    apart(lab, 'ICH-05')
    third = form(lab, 'ICH-05', 'alice', 21, both, kind='chat')
    formed(lab, 'ICH-05', third, everyone)
    select(lab, 'ICH-05', dict.fromkeys(everyone, third))
    conversation(lab, 'ICH-05', third)
    xcap(lab, 'ICH-06', 'alice', 'temporary-delete temporary-21', 200)
    lab.wait('ICH-06 neither system nor any user has the temporary group', lambda: gone(lab, third), 30)
    lab.wait('ICH-06 its call is released', lab.idle, 30)


if __name__ == '__main__':
    InterconnectLab('interconnect-chat', __doc__).run(body)
