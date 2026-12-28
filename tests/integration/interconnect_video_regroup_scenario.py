#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCVideo calls on regroups and temporary groups of groups of two interconnected systems, in a lab of
tools/interconnect-lab.py prepare ... --mcvideo.

One system's MCVideo server controls the call, the other's is the non-controlling function of its own group. Regroups
(IVR-01 to IVR-10) are made with a preconfigured group, temporary groups (IVR-11 to IVR-13) by the group management
servers.

Specifications: TS 24.281 clauses 9.2.1.5, 9.2.2.5 and 21; TS 24.581 clause 6.5; TS 24.481 clause 6.3.14.
"""

import json
import subprocess

from interconnect_lab import USERS, InterconnectVideoLab

OPERATIONS = {system: f'sip:operations@{system}.test' for system in 'ab'}
OF = {system: [user for user, (home, _) in USERS.items() if home == system] for system in 'ab'}
# Users who are shown each transmission; those of client-d accept them by hand.
VIEWERS = ('alice', 'carol', 'erin', 'bob', 'dave', 'frank')


# ------------------------------------------------------------------------------
def regroup(system, number):
    """The identity of a regroup controlled in a system."""
    return f'sip:regroup-{number}@{system}.test'


# ------------------------------------------------------------------------------
def held(lab, system):
    """The regroups a system knows."""
    return lab.role_status(system, 'mcvideo-server').get('regroups') or {}


# ------------------------------------------------------------------------------
def marked(lab):
    """The groups each system has regrouped."""
    return {system: lab.role_status(system, 'mcvideo-server').get('regrouped_groups') or {} for system in 'ab'}


# ------------------------------------------------------------------------------
def asked(lab, label, user, text, code, warning=''):
    """The user asks for a regroup or its removal, and is answered with this status code and warning."""
    lab.command(user, f'mcvideo-regroup {text}')
    action, identity = text.split()[:2]

    def answered():
        result = lab.video(user, 'regroup_result') or {}
        return (result.get('action') == action and result.get('regroup') == identity
                and result.get('status') == code and warning in result.get('warning', ''))  # fmt: skip

    lab.wait(f'{label} {user} is answered {code} {warning}'.strip(), answered)


# ------------------------------------------------------------------------------
def create(lab, label, user, identity, groups, told, preconfigured='regroup-preconf'):
    """The user regroups the groups; these users are told."""
    system = USERS[user][0]
    asked(lab, label, user, f'create {identity} sip:{preconfigured}@{system}.test groups {",".join(groups)}', 200)
    lab.wait(f'{label} {", ".join(told)} are told of the regroup',
             lambda: all(identity in (lab.video(one, 'regroups') or {}) for one in told))  # fmt: skip


# ------------------------------------------------------------------------------
def gone(lab, identity):
    """Neither system nor any user has the regroup."""
    return not any(identity in held(lab, system) for system in 'ab') and not any(
        identity in (lab.video(user, 'regroups') or {}) for user in lab.users
    )


# ------------------------------------------------------------------------------
def remove(lab, label, user, identity):
    """The user removes the regroup, which nobody then has."""
    asked(lab, label, user, f'remove {identity}', 200)
    lab.wait(f'{label} neither system nor any user has the regroup', lambda: gone(lab, identity))


# ------------------------------------------------------------------------------
def select(lab, label, choice):
    """The users select their groups, {user: group}, are affiliated to them and hold their keys."""
    for user, group in choice.items():
        lab.command(user, f'mcvideo-group {group} affiliate')
    lab.wait(f'{label} groups selected', lambda: all(
        lab.video(user, 'selected_group') == group and group in lab.video(user, 'affiliations', [])
        and (not lab.lab['protected'] or lab.video(user, 'group_key_id'))
        for user, group in choice.items()), 40)  # fmt: skip


# ------------------------------------------------------------------------------
def own_groups(lab, label):
    """Every user has selected the group of their own system."""
    select(lab, label, {user: OPERATIONS[USERS[user][0]] for user in lab.users})


# ------------------------------------------------------------------------------
def in_call(lab, users):
    """These users are in a call, and nobody else."""
    return all((lab.video(user, 'call_state', 'idle') == 'active') is (user in users) for user in lab.users)


# ------------------------------------------------------------------------------
def others(sender, users=VIEWERS):
    """The users who are shown the sender's transmissions."""
    return [user for user in users if user != sender]


# ------------------------------------------------------------------------------
def call(lab, label, caller, senders):
    """A call of the caller reaches the members of both groups; the senders transmit to all of them in turn."""
    lab.command(caller, 'mcvideo-call')
    lab.wait(f'{label} a call of {caller} reaches the members of both groups', lambda: in_call(lab, lab.users), 30)
    for sender in senders:
        lab.pictures(label, sender, others(sender))


# ------------------------------------------------------------------------------
def regroups(lab):
    """Group and user regroups with a preconfigured group (clauses 21.2 and 21.3)."""
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    own_groups(lab, 'IVR-01')
    first = regroup('a', 1)
    asked(lab, 'IVR-01', 'carol', f'create {first} sip:regroup-preconf@a.test groups {",".join(both)}', 403)
    create(lab, 'IVR-02', 'alice', first, both, everyone)
    lab.wait('IVR-02 each system has its own group regrouped',
             lambda: marked(lab) == {system: {OPERATIONS[system]: first} for system in 'ab'})  # fmt: skip
    lab.refused('IVR-03 a call on the regrouped group of system b', 'bob', 'mcvideo-call', 403, '148')
    select(lab, 'IVR-04', dict.fromkeys(everyone, first))
    call(lab, 'IVR-04', 'alice', ('alice', 'bob', 'carol'))
    lab.hang_up('IVR-04', *reversed(everyone))
    call(lab, 'IVR-05', 'bob', ('dave', 'alice'))
    lab.sound('IVR-05', 'dave', others('dave'))
    lab.sound('IVR-05', 'alice', others('alice'))
    remove(lab, 'IVR-06', 'bob', first)
    lab.wait('IVR-06 the call on the regroup is released', lab.idle, 30)
    # A call that is running in system b joins the regroup's call, and goes on after it.
    own_groups(lab, 'IVR-07')
    lab.command('dave', 'mcvideo-call')
    lab.wait('IVR-07 a call in system b only', lambda: in_call(lab, OF['b']))
    second = regroup('a', 2)
    create(lab, 'IVR-07', 'alice', second, both, everyone)
    select(lab, 'IVR-07', dict.fromkeys(OF['a'], second))
    call(lab, 'IVR-07', 'alice', ('alice', 'dave'))
    # Two users of system b, whose group is one participant in system a: one waits for the other, also after the split.
    lab.queued('IVR-08 joint call:', 'bob', 'dave')
    lab.follows('IVR-08 joint call:', 'bob', 'dave')
    lab.queued('IVR-08', 'dave', 'bob')
    remove(lab, 'IVR-08', 'alice', second)
    lab.wait('IVR-08 the call goes on in system b alone', lambda: not lab.sessions('a') and in_call(lab, OF['b']), 30)
    lab.check('IVR-08 dave goes on, bob waits', lab.video('dave', 'transmitting') and not lab.video('bob', 'transmitting'))
    lab.follows('IVR-08', 'dave', 'bob')
    lab.pictures('IVR-08', 'bob', ['dave', 'frank'])
    lab.hang_up('IVR-08', *everyone)
    # The same from system b, and removed by a user of system a.
    third = regroup('b', 1)
    own_groups(lab, 'IVR-09')
    create(lab, 'IVR-09', 'bob', third, both, everyone)
    select(lab, 'IVR-09', dict.fromkeys(everyone, third))
    call(lab, 'IVR-09', 'carol', ('erin', 'bob'))
    lab.hang_up('IVR-09', *reversed(everyone))
    remove(lab, 'IVR-09', 'alice', third)
    # A regroup of users, and one with a chat group's configuration.
    users, named = regroup('a', 4), ['alice', 'bob', 'dave']
    own_groups(lab, 'IVR-10')
    asked(lab, 'IVR-10', 'alice',
          f'create {users} sip:regroup-preconf@a.test users {",".join(lab.ids[one] for one in named)}', 200)  # fmt: skip
    lab.wait('IVR-10 the users are told, the others not',
             lambda: all((users in (lab.video(one, 'regroups') or {})) is (one in named) for one in everyone))  # fmt: skip
    select(lab, 'IVR-10', {'bob': users})
    lab.command('bob', 'mcvideo-call')
    lab.wait('IVR-10 a call of bob reaches the users', lambda: in_call(lab, named))
    lab.pictures('IVR-10', 'alice', ['bob', 'dave'])
    lab.hang_up('IVR-10', *named)
    remove(lab, 'IVR-10', 'bob', users)
    chat = regroup('a', 3)
    own_groups(lab, 'IVR-10 chat')
    create(lab, 'IVR-10 chat', 'alice', chat, both, everyone, 'regroup-chat')
    select(lab, 'IVR-10 chat', dict.fromkeys(everyone, chat))
    for user in named:
        lab.command(user, f'mcvideo-chat {chat}')
        lab.wait(f'IVR-10 chat {user} joins', lambda user=user: lab.active(user))
    lab.check('IVR-10 chat nobody else is in the call', in_call(lab, named))
    lab.pictures('IVR-10 chat', 'dave', ['alice', 'bob'])
    lab.pictures('IVR-10 chat', 'alice', ['bob', 'dave'])
    lab.hang_up('IVR-10 chat', *named)
    remove(lab, 'IVR-10 chat', 'alice', chat)


# ------------------------------------------------------------------------------
def temporary_groups(lab):
    """Temporary groups formed at the group management servers (TS 24.481 clause 6.3.14)."""
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    for label, owner, senders in (('IVR-11', 'alice', ('alice', 'dave')), ('IVR-12', 'bob', ('bob', 'carol'))):
        system = USERS[owner][0]
        identity = f'sip:temporary-{label.lower()}@{system}.test'
        own_groups(lab, label)
        request(lab, label, owner, f'temporary-create {label.lower()} {identity} {",".join(both)}'
                + ' protected' * bool(lab.lab['protected']))  # fmt: skip
        lab.wait(f'{label} both systems have their group regrouped',
                 lambda: marked(lab) == {system: {OPERATIONS[system]: identity} for system in 'ab'}, 30)  # fmt: skip
        select(lab, label, dict.fromkeys(everyone, identity))
        call(lab, label, owner, senders)
        request(lab, label, owner, f'temporary-delete {label.lower()}')
        lab.wait(f'{label} no group is regrouped', lambda: not any(marked(lab).values()), 60)
        lab.wait(f'{label} its call is released', lab.idle, 30)
    own_groups(lab, 'IVR-13')
    lab.command('carol', 'mcvideo-call')
    lab.wait('IVR-13 a call in system a alone', lambda: in_call(lab, OF['a']))
    lab.hang_up('IVR-13', *OF['a'])


# ------------------------------------------------------------------------------
def request(lab, label, user, text):
    """The user's group management request is answered with 200."""
    before = (lab.status(user).get('xcap_last') or {}).get('seq', 0)
    lab.command(user, text)
    last = lambda: lab.status(user).get('xcap_last') or {}
    lab.wait(f'{label} {user}: {text.split()[0]}', lambda: last().get('seq', 0) > before and last().get('status') == 200)


# ------------------------------------------------------------------------------
def trusted_aid(lab):
    """Trusted mutual aid: system b names the members of a group both systems share, and system a invites them."""
    path = lab.directory / 'b/generated/mcvideo-server.json'
    before = path.read_text()

    def restart(text):
        path.write_text(text)
        # One after the other: containers restarted at once may exchange their addresses, which the gateway still uses.
        for roles in (['mcvideo-server'], sorted({role for _, role in USERS.values()})):
            subprocess.run([*lab.compose('b'), 'restart', '-t', '1', *roles], check=True, capture_output=True)
        lab.ready()

    config = json.loads(before)
    for partner in config['mcvideo']['interconnection']['partners'].values():
        partner['mutual_aid'] = 'trusted'
    restart(json.dumps(config, indent=2) + '\n')
    try:
        users = ('alice', 'carol', 'bob', 'dave')
        choice = dict.fromkeys(users[:2], OPERATIONS['a']) | dict.fromkeys(users[2:], 'sip:shared@b.test')
        select(lab, 'IVR-14', choice)
        identity = regroup('a', 7)
        create(lab, 'IVR-14', 'alice', identity, [OPERATIONS['a'], 'sip:shared@b.test'], users)
        select(lab, 'IVR-14', dict.fromkeys(users, identity))
        for caller, sender in (('alice', 'dave'), ('bob', 'alice')):
            lab.command(caller, 'mcvideo-call')
            lab.wait(f'IVR-14 a call of {caller} reaches the members system b named', lambda: lab.active(*users), 30)
            lab.check('IVR-14 system b controls no call', not lab.sessions('b'))
            lab.pictures('IVR-14', sender, others(sender, users))
            lab.hang_up('IVR-14', *lab.users)
        remove(lab, 'IVR-14', 'bob', identity)
    finally:
        restart(before)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    regroups(lab)
    temporary_groups(lab)
    trusted_aid(lab)


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-regroup', __doc__).run(body)
