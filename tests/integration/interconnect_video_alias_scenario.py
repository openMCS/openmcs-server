#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCVideo functional aliases over two interconnected systems, in a lab of tools/interconnect-lab.py prepare ...
--mcvideo --private-call: the system in an alias's domain owns it.

Specifications: TS 24.281 clauses 20.2.2.2.5 to 20.2.2.2.10, 10.2.2.3.1.1 and 22.4.2.2.
"""

import subprocess

from interconnect_lab import InterconnectVideoLab


# ------------------------------------------------------------------------------
def alias(name, system):
    """An alias of a system."""
    return f'sip:{name}.alias@{system}.test'


# ------------------------------------------------------------------------------
def holders(lab, name, system):
    """Who has activated an alias, as its own system knows it."""
    held = (lab.role_status(system, 'mcvideo-server').get('functional_aliases') or {}).get(alias(name, system), [])
    return [next(user for user, value in lab.ids.items() if value == holder) for holder in held]


# ------------------------------------------------------------------------------
def told(lab, user, action, name, outcome):
    """A predicate: the user's last request about the alias had this outcome (clause 20.2.2.2.5)."""

    def check():
        last = lab.video(user, 'functional_alias_result') or {}
        return last.get('action') == action and (last.get('outcomes') or {}).get(name) == outcome

    return check


# ------------------------------------------------------------------------------
def in_call(lab, *users):
    """These users are in a call, and nobody else."""
    return all((lab.video(user, 'call_state', 'idle') == 'active') is (user in users) for user in lab.users)


# ------------------------------------------------------------------------------
def hold(lab, label, user, name, system):
    """The user activates an alias and has it alone or as well."""
    lab.command(user, f'mcvideo-fa activate {alias(name, system)}')
    lab.wait(f'{label} {user} activates {name} of system {system}',
             lambda: told(lab, user, 'activate', alias(name, system), 'activated')()
             and user in holders(lab, name, system))  # fmt: skip


# ------------------------------------------------------------------------------
def release(lab, label, user, name, system):
    """The user deactivates an alias, which leaves its owner without it."""
    lab.command(user, f'mcvideo-fa deactivate {alias(name, system)}')
    lab.wait(f'{label} {user} deactivates {name} of system {system}', lambda: user not in holders(lab, name, system)
             and alias(name, system) not in (lab.video(user, 'functional_aliases') or []))  # fmt: skip


# ------------------------------------------------------------------------------
def taken_over(lab, label, first, second, system):
    """The alias "duty" moves from its holder to the second user, of the other system, who is offered it."""
    name = alias('duty', system)
    hold(lab, label, first, 'duty', system)
    lab.command(second, f'mcvideo-fa activate {name}')
    lab.wait(f'{label} {second} is offered the take-over', told(lab, second, 'activate', name, 'take-over-possible'))
    lab.check(f'{label} {first} still has it', holders(lab, 'duty', system) == [first])
    lab.command(second, f'mcvideo-fa takeover {name}')
    lab.wait(f'{label} {second} takes it over', lambda: holders(lab, 'duty', system) == [second]
             and told(lab, second, 'takeover', name, 'activated')())  # fmt: skip
    lab.wait(f'{label} {first} is told', lambda: name not in (lab.video(first, 'functional_aliases') or []))


# ------------------------------------------------------------------------------
def called(lab, label, caller, name, system, holder):
    """A private call to the alias reaches its holder, who is told the alias."""
    lab.command(caller, f'mcvideo-private-fa {alias(name, system)} auto')
    lab.wait(f'{label} {caller} calls {name} of system {system} and reaches {holder}',
             lambda: in_call(lab, caller, holder), 30)  # fmt: skip
    lab.check(f'{label} {holder} is told the alias',
              lab.video(holder, 'called_functional_alias') == alias(name, system))  # fmt: skip
    lab.pictures(label, caller, [holder])
    lab.pictures(label, holder, [caller])
    lab.hang_up(label, caller)


# ------------------------------------------------------------------------------
def presented(lab, label, caller, name, system, callee):
    """The callee sees the caller's alias, which the caller's own system vouches for."""
    lab.command(caller, f'mcvideo-fa use {alias(name, system)}')
    lab.command(caller, f'mcvideo-private {lab.ids[callee]} auto')
    lab.wait(f'{label} {callee} sees {caller} call as {name} of system {system}', lambda: in_call(lab, caller, callee)
             and lab.video(callee, 'calling_functional_alias') == alias(name, system), 30)  # fmt: skip
    lab.hang_up(label, caller)
    lab.command(caller, 'mcvideo-fa use none')


# ------------------------------------------------------------------------------
def restarted(lab, label, system):
    """The MCVideo server of a system restarts, and has nothing in memory."""
    before = lab.role_status(system, 'mcvideo-server').get('instance_id')
    subprocess.run([*lab.compose(system), 'restart', '-t', '1', 'mcvideo-server'], check=True, capture_output=True)
    lab.wait(f'{label} the MCVideo server of system {system} is back',
             lambda: lab.role_status(system, 'mcvideo-server').get('instance_id') not in (None, before))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    # The outcome of a change is in the NOTIFY of the user's own aliases, which this client asks for on command.
    for user in ('alice', 'carol', 'bob', 'dave'):
        lab.command(user, 'mcvideo-fa-subscribe')
        lab.wait(f'{user} follows the own aliases', lambda user=user: lab.video(user, 'functional_alias_status_known'))
    taken_over(lab, 'IVF-01', 'alice', 'dave', 'b')
    taken_over(lab, 'IVF-02', 'bob', 'carol', 'a')
    called(lab, 'IVF-03', 'alice', 'duty', 'b', 'dave')
    called(lab, 'IVF-04', 'bob', 'duty', 'a', 'carol')
    presented(lab, 'IVF-05', 'carol', 'duty', 'a', 'bob')
    # One set of a user's holds aliases of both systems.
    hold(lab, 'IVF-06', 'carol', 'patrol', 'b')
    lab.check('IVF-06 carol keeps the alias of system a', holders(lab, 'duty', 'a') == ['carol'])
    presented(lab, 'IVF-06', 'carol', 'patrol', 'b', 'bob')
    hold(lab, 'IVF-06', 'bob', 'patrol', 'b')
    # An ad hoc call that names the alias invites every holder.
    lab.command('alice', f'mcvideo-adhoc {alias("patrol", "b")}')
    lab.wait('IVF-07 ad hoc call of alice and the holders', lambda: in_call(lab, 'alice', 'carol', 'bob'), 30)
    lab.pictures('IVF-07', 'carol', ['alice', 'bob'])
    lab.hang_up('IVF-07', *lab.users)
    # Who has an alias, for a user with the right to follow it (clause 20.2.2.2.10).
    lab.command('carol', f'mcvideo-fa-subscribe {alias("patrol", "b")}')
    followed = lambda: str((lab.video('carol', 'alias_users') or {}).get(alias('patrol', 'b')))
    lab.wait('IVF-08 carol is told who has patrol of system b',
             lambda: all(lab.ids[user] in followed() for user in ('carol', 'bob')))  # fmt: skip
    release(lab, 'IVF-08', 'bob', 'patrol', 'b')
    lab.wait('IVF-08 carol is told that bob has not', lambda: lab.ids['bob'] not in followed())
    # What the owner does not give the partner's users, and an alias nobody has.
    lab.command('alice', f'mcvideo-fa activate {alias("closed", "b")}')
    lab.wait('IVF-09 closed of system b is refused to alice', told(lab, 'alice', 'activate', alias('closed', 'b'), 'refused'))
    lab.refused('IVF-09 nobody is named for it', 'alice', f'mcvideo-private-fa {alias("closed", "b")} auto', 403)
    release(lab, 'IVF-10', 'dave', 'duty', 'b')
    lab.refused('IVF-10 nobody has duty of system b', 'alice', f'mcvideo-private-fa {alias("duty", "b")} auto', 403)
    # A restart of the owner: the holder's system activates the alias there again.
    restarted(lab, 'IVF-11', 'b')
    lab.wait('IVF-11 carol has patrol of system b again', lambda: holders(lab, 'patrol', 'b') == ['carol'], 40)
    # A restart of the holder's system, which no longer knows its users: the owner gives the alias to nobody.
    restarted(lab, 'IVF-12', 'a')
    lab.wait('IVF-12 nobody has patrol of system b', lambda: not holders(lab, 'patrol', 'b'), 40)


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-alias', __doc__).run(body)
