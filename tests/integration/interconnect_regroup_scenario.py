#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Regroups of the groups and users of two interconnected systems, in a lab of tools/interconnect-lab.py.

Specifications: TS 24.379 clauses 10.1.1.4.1.2, 10.1.1.5.2.2, 10.1.1.5.2.3, 10.1.1.5.5, 10.1.2.4.1.1 and 16; TS 23.379
clause 10.6.2.4.
"""

from interconnect_lab import InterconnectLab, USERS

OPERATIONS = {system: f'sip:operations@{system}.test' for system in 'ab'}
OF = {system: [user for user in USERS if USERS[user][0] == system] for system in 'ab'}


# ------------------------------------------------------------------------------
def regroup(system, number):
    """The identity of a regroup controlled in a system."""
    return f'sip:regroup-{number}@{system}.test'


# ------------------------------------------------------------------------------
def held(lab, system):
    """The regroups a system knows."""
    return lab.role_status(system, 'mcptt-server').get('regroups') or {}


# ------------------------------------------------------------------------------
def asked(lab, label, user, text, code, warning=''):
    """The user asks for a regroup or its removal, and is answered with this status code and warning."""
    before = lab.status(user).get('regroup_result')
    lab.command(user, f'regroup {text}')
    result = lambda: lab.status(user).get('regroup_result') or {}
    lab.wait(f'{label} {user} is answered {code} {warning}'.strip(), lambda: result() != before
             and result().get('status') == code and warning in result().get('warning', ''))  # fmt: skip


# ------------------------------------------------------------------------------
def create(lab, label, user, identity, groups, told, preconfigured='regroup-preconf'):
    """The user regroups the groups; these users are told."""
    system = USERS[user][0]
    asked(lab, label, user, f'create {identity} sip:{preconfigured}@{system}.test {",".join(groups)}', 200)
    lab.wait(f'{label} {", ".join(told)} are told of the regroup',
             lambda: all(identity in (lab.status(one).get('regroups') or {}) for one in told))  # fmt: skip


# ------------------------------------------------------------------------------
def remove(lab, label, user, identity):
    """The user removes the regroup, which nobody then has."""
    asked(lab, label, user, f'remove {identity}', 200)
    lab.wait(f'{label} neither system nor any user has the regroup', lambda: gone(lab, identity))


# ------------------------------------------------------------------------------
def gone(lab, identity):
    """Neither system nor any user has the regroup."""
    return not any(identity in held(lab, system) for system in 'ab') and not any(
        identity in (lab.status(user).get('regroups') or {}) for user in lab.users
    )


# ------------------------------------------------------------------------------
def select(lab, label, choice):
    """The users select their groups, {user: group}, and are affiliated to them."""
    for user, group in choice.items():
        if lab.status(user).get('group_id') != group:
            lab.command(user, f'group {group}')
    lab.wait(f'{label} groups selected', lambda: all(
        lab.status(user).get('group_id') == group and lab.status(user).get('affiliated')
        for user, group in choice.items()), 40)  # fmt: skip


# ------------------------------------------------------------------------------
def in_call(lab, users):
    """These users are in a call."""
    return all(lab.status(user).get('call_state') == 'active' for user in users)


# ------------------------------------------------------------------------------
def released(lab, label):
    """Everybody leaves the call."""
    for user in lab.users:
        if lab.status(user).get('call_state') != 'idle':
            lab.command(user, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    select(lab, 'IRG-01', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    # A regroup of a group of each system, controlled by the system of the user who asks.
    first = regroup('a', 1)
    asked(lab, 'IRG-01', 'carol', f'create {first} sip:regroup-preconf@a.test {",".join(both)}', 403, '160')
    create(lab, 'IRG-02', 'alice', first, both, everyone)
    lab.wait('IRG-02 each system has its own group regrouped', lambda: all(
        lab.role_status(system, 'mcptt-server').get('regrouped_groups') == {OPERATIONS[system]: first}
        for system in 'ab'))  # fmt: skip
    lab.command('bob', 'call')
    lab.wait('IRG-03 a call on the regrouped group of system b is refused', lab.rejected('bob', 403, '148'))
    select(lab, 'IRG-04', dict.fromkeys(everyone, first))
    lab.command('alice', 'call')
    lab.wait('IRG-04 a call of alice reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.speech('IRG-04', 'alice', ['bob', 'dave', 'carol'])
    lab.speech('IRG-04', 'bob', ['alice', 'erin', 'dave'], 'bravo.wav')
    lab.speech('IRG-04', 'carol', ['frank', 'grace'])
    released(lab, 'IRG-04')
    lab.command('bob', 'call')
    lab.wait('IRG-05 a call of bob reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.speech('IRG-05', 'dave', ['alice', 'bob'])
    lab.speech('IRG-05', 'alice', ['bob', 'heidi'], 'bravo.wav')
    remove(lab, 'IRG-06', 'bob', first)
    lab.wait('IRG-06 the call on the regroup is released', lab.idle, 30)
    # A call that is running in system b joins the regroup's call, and goes on after it.
    select(lab, 'IRG-07', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    lab.command('dave', 'call')
    lab.wait('IRG-07 a call in system b only', lambda: in_call(lab, OF['b']) and not in_call(lab, ['alice']))
    second = regroup('a', 2)
    create(lab, 'IRG-07', 'alice', second, both, everyone)
    select(lab, 'IRG-07', dict.fromkeys(OF['a'], second))
    lab.command('alice', 'call')
    lab.wait('IRG-07 the members of system a are in the call', lambda: in_call(lab, everyone))
    lab.speech('IRG-07', 'alice', ['carol', 'bob', 'dave'])
    lab.speech('IRG-07', 'dave', ['alice', 'bob'], 'bravo.wav')
    remove(lab, 'IRG-08', 'alice', second)
    lab.wait('IRG-08 system a has no call', lambda: not lab.sessions('a')
             and all(lab.status(user).get('call_state') == 'idle' for user in OF['a']), 30)  # fmt: skip
    lab.check('IRG-08 the call in system b goes on', in_call(lab, OF['b']))
    lab.speech('IRG-08', 'bob', ['dave', 'frank'])
    released(lab, 'IRG-08')
    # The same from system b, and removed by a user of system a.
    third = regroup('b', 1)
    select(lab, 'IRG-09', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    create(lab, 'IRG-09', 'bob', third, both, everyone)
    select(lab, 'IRG-09', dict.fromkeys(everyone, third))
    lab.command('carol', 'call')
    lab.wait('IRG-09 a call of carol reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.speech('IRG-09', 'erin', ['bob', 'alice'])
    released(lab, 'IRG-09')
    asked(lab, 'IRG-10', 'dave', f'remove {third}', 403, '161')
    remove(lab, 'IRG-10', 'alice', third)


if __name__ == '__main__':
    InterconnectLab('interconnect-regroup', __doc__).run(body)
