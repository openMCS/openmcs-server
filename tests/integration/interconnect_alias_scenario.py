#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Functional aliases over two interconnected systems, in a lab of tools/interconnect-lab.py.

Specifications: TS 24.379 clauses 9A.2.2.2.3, 9A.2.2.2.6 to 9A.2.2.2.8, 9A.2.2.2.10, 9A.2.2.3.3, 11.1.1.4.2 and
17.4.2.2.
"""

import subprocess

from interconnect_lab import InterconnectLab, USERS


# ------------------------------------------------------------------------------
def alias(name, system):
    """An alias of tools/interconnect-lab.py."""
    return f'sip:{name}.alias@{system}.test'


# ------------------------------------------------------------------------------
def holders(lab, name, system):
    """Who has activated an alias, as its own system knows it."""
    held = (lab.role_status(system, 'mcptt-server').get('functional_aliases') or {}).get(alias(name, system), [])
    return [next(user for user, value in lab.ids.items() if value == holder) for holder in held]


# ------------------------------------------------------------------------------
def told(lab, user, action, name, outcome, code=200):
    """A predicate: the user's last request about the alias had this answer and outcome (clause 9A.2.2.2.5)."""

    def check():
        last = lab.status(user).get('last_fa_result') or {}
        return (last.get('action') == action and last.get('status') == code
                and (last.get('outcomes') or {}).get(name) == outcome)  # fmt: skip

    return check


# ------------------------------------------------------------------------------
def active(lab, users):
    """These users are in a call, and nobody else."""
    return all(lab.status(user).get('call_state') == ('active' if user in users else 'idle') for user in lab.users)


# ------------------------------------------------------------------------------
def hold(lab, label, user, name, system):
    """The user activates an alias and has it alone or as well."""
    lab.command(user, f'fa activate {alias(name, system)}')
    lab.wait(f'{label} {user} activates {name} of system {system}',
             lambda: told(lab, user, 'activate', alias(name, system), 'activated')()
             and user in holders(lab, name, system))  # fmt: skip


# ------------------------------------------------------------------------------
def release(lab, label, user, name, system):
    """The user deactivates an alias, which leaves its owner without it."""
    lab.command(user, f'fa deactivate {alias(name, system)}')
    lab.wait(f'{label} {user} deactivates {name} of system {system}', lambda: user not in holders(lab, name, system)
             and alias(name, system) not in lab.status(user).get('active_functional_aliases', []))  # fmt: skip


# ------------------------------------------------------------------------------
def taken_over(lab, label, first, second, system):
    """The alias "duty" moves from its holder to the second user, of the other system, who is offered it."""
    name = alias('duty', system)
    hold(lab, label, first, 'duty', system)
    lab.command(second, f'fa activate {name}')
    lab.wait(f'{label} {second} is offered the take-over', told(lab, second, 'activate', name, 'take-over-possible'))
    lab.check(f'{label} {first} still has it', holders(lab, 'duty', system) == [first])
    lab.command(second, f'fa takeover {name}')
    lab.wait(f'{label} {second} takes it over', lambda: holders(lab, 'duty', system) == [second]
             and told(lab, second, 'takeover', name, 'activated')())  # fmt: skip
    lab.wait(f'{label} {first} is told', lambda: name not in lab.status(first).get('active_functional_aliases', [name]))


# ------------------------------------------------------------------------------
def called(lab, label, caller, name, system, holder):
    """A private call to the alias reaches its holder (clause 11.1.1.4.2 step 8a), who is told the alias."""
    lab.command(caller, f'private-fa {alias(name, system)} auto')
    lab.wait(f'{label} {caller} calls {name} of system {system} and reaches {holder}',
             lambda: active(lab, (caller, holder)))  # fmt: skip
    lab.check(f'{label} {holder} is told the alias',
              lab.status(holder).get('called_functional_alias') == alias(name, system))  # fmt: skip
    lab.speech(label, caller, [holder])
    lab.command(caller, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def groups_of_holders(lab, label, caller, system, others):
    """Every holder of "patrol" rings in a first-to-answer call (clause 11.1.1.4.2 step 12a) and is invited to an ad
    hoc group call that names it (clause 17.4.2.2 step 12b)."""
    name = alias('patrol', system)
    # First, while the system of the caller does not know who has the alias.
    lab.command(caller, f'adhoc {name}')
    lab.wait(f'{label} ad hoc call of {caller} and the holders', lambda: active(lab, (caller, *others)))
    lab.speech(label, others[0], [caller, others[1]])
    lab.command(caller, 'hangup')
    lab.wait(f'{label} ad hoc call released', lab.idle, 30)
    for user in others:
        lab.command(user, 'answer-mode manual')
    lab.command(caller, f'first-to-answer-fa {name}')
    lab.wait(f'{label} {" and ".join(others)} ring',
             lambda: all(lab.status(user).get('call_state') == 'ringing' for user in others))  # fmt: skip
    lab.command(others[1], 'answer')
    lab.wait(f'{label} {others[1]} answers first', lambda: active(lab, (caller, others[1])))
    lab.command(caller, 'hangup')
    lab.wait(f'{label} first-to-answer call released', lab.idle, 30)
    for user in others:
        lab.command(user, 'answer-mode auto')


# ------------------------------------------------------------------------------
def presented(lab, label, caller, name, system, callee):
    """The callee sees the caller's alias, which the caller's own system vouches for."""
    lab.command(caller, f'fa use {alias(name, system)}')
    lab.command(caller, f'private {lab.ids[callee]} auto')
    lab.wait(f'{label} {callee} sees {caller} call as {name} of system {system}', lambda: active(lab, (caller, callee))
             and lab.status(callee).get('calling_functional_alias') == alias(name, system))  # fmt: skip
    lab.command(caller, 'hangup')
    lab.command(caller, 'fa use none')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def restarted(lab, label, system):
    """The MCPTT server of a system restarts, and has nothing in memory."""
    before = lab.role_status(system, 'mcptt-server').get('instance_id')
    subprocess.run([*lab.compose(system), 'restart', '-t', '1', 'mcptt-server'], check=True, capture_output=True)
    lab.wait(f'{label} the MCPTT server of system {system} is back',
             lambda: lab.role_status(system, 'mcptt-server').get('instance_id') not in (None, before))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for user in ('alice', 'carol', 'bob', 'dave'):
        lab.command(user, 'answer-mode auto')
    taken_over(lab, 'ICF-01', 'alice', 'dave', 'b')
    taken_over(lab, 'ICF-02', 'bob', 'carol', 'a')
    called(lab, 'ICF-03', 'alice', 'duty', 'b', 'dave')
    called(lab, 'ICF-04', 'bob', 'duty', 'a', 'carol')
    presented(lab, 'ICF-05', 'carol', 'duty', 'a', 'bob')
    # One set of a user's holds aliases of both systems.
    hold(lab, 'ICF-06', 'carol', 'patrol', 'b')
    lab.check('ICF-06 carol keeps the alias of system a', holders(lab, 'duty', 'a') == ['carol'])
    presented(lab, 'ICF-06', 'carol', 'patrol', 'b', 'bob')
    hold(lab, 'ICF-06', 'bob', 'patrol', 'b')
    groups_of_holders(lab, 'ICF-07', 'alice', 'b', ('carol', 'bob'))
    # Who has an alias, for a user with the right to follow it (clause 9A.2.2.2.10).
    lab.command('carol', f'fa follow {alias("patrol", "b")}')
    followed = lambda: str((lab.status('carol').get('alias_users') or {}).get(alias('patrol', 'b')))
    lab.wait('ICF-08 carol is told who has patrol of system b',
             lambda: all(lab.ids[user] in followed() for user in ('carol', 'bob')))  # fmt: skip
    release(lab, 'ICF-08', 'bob', 'patrol', 'b')
    lab.wait('ICF-08 carol is told that bob has not', lambda: lab.ids['bob'] not in followed())
    # Which aliases a user of the other system has, for a user with the right to ask (clause 9A.2.2.2.9).
    carol, bob = lab.ids['carol'], lab.ids['bob']
    watched = lambda one, other: (lab.status(one).get('user_aliases') or {}).get(other)
    lab.command('dave', f'fa watch {carol}')
    lab.wait('ICF-13 dave is told the aliases of carol', lambda: watched('dave', carol) == {
        alias('duty', 'a'): 'activated', alias('patrol', 'b'): 'activated'})  # fmt: skip
    release(lab, 'ICF-13', 'carol', 'patrol', 'b')
    lab.wait('ICF-13 dave is told of the change', lambda: watched('dave', carol) == {alias('duty', 'a'): 'activated'})
    hold(lab, 'ICF-13', 'carol', 'patrol', 'b')
    lab.command('carol', f'fa watch {bob}')
    lab.wait('ICF-13 carol is told that bob has none', lambda: watched('carol', bob) == {})
    lab.command('alice', f'fa watch {bob}')
    lab.wait('ICF-13 alice may not ask', lambda: lab.status('alice').get('user_aliases_result') == {'user': bob, 'status': 403})
    # What the owner does not give the partner's users, and an alias nobody has.
    lab.command('alice', f'fa activate {alias("closed", "b")}')
    lab.wait('ICF-09 closed of system b is refused to alice', told(lab, 'alice', 'activate', alias('closed', 'b'), 'refused'))
    lab.command('alice', f'private-fa {alias("closed", "b")} auto')
    lab.wait('ICF-09 nobody is named for it', lab.rejected('alice', 403))
    release(lab, 'ICF-10', 'dave', 'duty', 'b')
    lab.command('alice', f'private-fa {alias("duty", "b")} auto')
    lab.wait('ICF-10 nobody has duty of system b', lab.rejected('alice', 403))
    release(lab, 'ICF-11', 'carol', 'patrol', 'b')
    hold(lab, 'ICF-11', 'carol', 'patrol', 'b')
    # A restart of the owner: the holder's system activates the alias there again.
    restarted(lab, 'ICF-11', 'b')
    lab.wait('ICF-11 carol has patrol of system b again', lambda: holders(lab, 'patrol', 'b') == ['carol'], 40)
    called(lab, 'ICF-11', 'alice', 'patrol', 'b', 'carol')
    # A restart of the holder's system, which no longer knows its users: the owner gives the alias to nobody.
    restarted(lab, 'ICF-12', 'a')
    lab.wait('ICF-12 nobody has patrol of system b', lambda: not holders(lab, 'patrol', 'b'), 40)


if __name__ == '__main__':
    InterconnectLab('interconnect-alias', __doc__).run(body)
