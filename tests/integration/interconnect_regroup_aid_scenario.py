#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Regroups of two interconnected systems, in a lab of tools/interconnect-lab.py: chat groups and users, what a system
refuses its partner, a system that is away or has restarted, and the two forms of mutual aid.

Specifications: TS 24.379 clauses 10.1.1.4.1.2, 10.1.1.5.2.2, 10.1.2.4.1.1 and 16; TS 24.380 clause 6.3.4.4.
"""

import json
import subprocess
import time

from interconnect_lab import InterconnectLab, USERS
from interconnect_regroup_scenario import OF, OPERATIONS, asked, create, held, in_call, regroup, released, remove, select


# ------------------------------------------------------------------------------
def restarted(lab, label, servers=(), clients=()):
    """MCPTT servers and all clients of these systems restart."""
    before = {system: lab.role_status(system, 'mcptt-server').get('instance_id') for system in servers}
    for systems, roles in ((servers, ['mcptt-server']), (clients, sorted({role for _, role in USERS.values()}))):
        running = [subprocess.Popen([*lab.compose(system), 'restart', '-t', '1', *roles],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for system in systems]  # fmt: skip
        lab.check(f'{label} {", ".join(roles)} of {", ".join(systems) or "no system"} restarted',
                  not any(process.wait() for process in running))  # fmt: skip
        if systems is servers:
            lab.wait(f'{label} servers back', lambda: all(
                lab.role_status(system, 'mcptt-server').get('instance_id') not in (None, one)
                for system, one in before.items()))  # fmt: skip


# ------------------------------------------------------------------------------
def mutual_aid(lab, system, value):
    """What the partner gets from this system (docs/DEVELOPER_GUIDE.md, "Interconnection"), from the next start."""
    path = lab.directory / system / 'generated/mcptt-server.json'
    config = json.loads(path.read_text())
    for partner in config['mcptt']['interconnection']['partners'].values():
        partner['mutual_aid'] = value
    path.write_text(json.dumps(config, indent=2) + '\n')


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    # A chat group's configuration: the members join at their own system (interconnect_chat_scenario.py).
    chat = regroup('a', 3)
    select(lab, 'IRG-11', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    create(lab, 'IRG-11', 'alice', chat, both, everyone, 'regroup-chat')
    joined = ['alice', 'bob', 'dave']
    select(lab, 'IRG-11', dict.fromkeys(joined, chat))
    for user in joined:
        lab.command(user, 'chat')
        lab.wait(f'IRG-11 {user} joins the chat group call', lambda: in_call(lab, [user]))
    lab.speech('IRG-11', 'dave', ['alice', 'bob'])
    released(lab, 'IRG-11')
    remove(lab, 'IRG-11', 'alice', chat)
    # A regroup of users.
    users, named = regroup('a', 4), ['alice', 'bob', 'dave']
    asked(lab, 'IRG-12', 'alice', f'users {users} sip:regroup-preconf@a.test {",".join(lab.ids[one] for one in named)}', 200)
    lab.wait('IRG-12 the users are told', lambda: all(users in (lab.status(one).get('regroups') or {}) for one in named))
    lab.check('IRG-12 the others are not', not any(users in (lab.status(one).get('regroups') or {})
                                                   for one in everyone if one not in named))  # fmt: skip
    select(lab, 'IRG-12', {'bob': users})
    lab.command('bob', 'call')
    lab.wait('IRG-12 a call of bob reaches the users', lambda: in_call(lab, named))
    lab.speech('IRG-12', 'alice', ['bob', 'dave'])
    released(lab, 'IRG-12')
    remove(lab, 'IRG-12', 'bob', users)
    # What a system refuses its partner.
    asked(lab, 'IRG-13', 'alice', f'create {regroup("a", 5)} sip:operations-ric-preconf@a.test {",".join(both)}', 480, '100')
    asked(lab, 'IRG-13', 'alice', f'create {regroup("b", 5)} sip:regroup-preconf@a.test {",".join(both)}', 480, '100')
    lab.check('IRG-13 nothing is left of them', not held(lab, 'a') and not held(lab, 'b'))
    # System b is away while its user talks: system a takes the floor back, and the call goes on when b returns.
    away = regroup('a', 9)
    select(lab, 'IRG-18', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    create(lab, 'IRG-18', 'alice', away, both, everyone)
    select(lab, 'IRG-18', dict.fromkeys(everyone, away))
    lab.command('alice', 'call')
    lab.wait('IRG-18 a call reaches the members of both groups', lambda: in_call(lab, everyone))
    lab.command('dave', 'ptt /artifacts/speech/alpha.wav')
    lab.wait('IRG-18 alice hears dave', lambda: lab.ids['dave'] in lab.status('alice').get('talkers', []))
    server = subprocess.run([*lab.compose('b'), 'ps', '-q', 'mcptt-server'], check=True, capture_output=True, text=True)
    subprocess.run(['docker', 'pause', server.stdout.strip()], check=True, capture_output=True)
    try:
        lab.wait('IRG-18 the floor is idle in system a', lambda: not lab.status('alice').get('talkers'), 15)
        lab.speech('IRG-18', 'alice', ['carol', 'erin'])
    finally:
        subprocess.run(['docker', 'unpause', server.stdout.strip()], check=True, capture_output=True)
    lab.wait('IRG-18 the floor of dave is over', lambda: not lab.status('dave').get('talking'), 20)
    time.sleep(1)
    lab.speech('IRG-18', 'dave', ['alice', 'bob'], 'bravo.wav')
    released(lab, 'IRG-18')
    remove(lab, 'IRG-18', 'alice', away)
    # System a restarts and has lost its regroup: its removal in system b ends it there.
    lost = regroup('a', 6)
    select(lab, 'IRG-14', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    create(lab, 'IRG-14', 'alice', lost, both, everyone)
    restarted(lab, 'IRG-14', servers='a')
    asked(lab, 'IRG-14', 'bob', f'remove {lost}', 403, '163')
    lab.wait('IRG-14 system b has no regroup', lambda: not held(lab, 'b') and not any(
        lost in (lab.status(user).get('regroups') or {}) for user in OF['b']))  # fmt: skip
    # Trusted mutual aid: system b names the members of a group both systems share, and system a invites them.
    mutual_aid(lab, 'b', 'trusted')
    restarted(lab, 'IRG-15', servers='b', clients='ab')
    lab.ready()
    choice = dict.fromkeys(('alice', 'carol'), OPERATIONS['a']) | dict.fromkeys(('bob', 'dave'), 'sip:shared@b.test')
    select(lab, 'IRG-15', choice)
    trusted = regroup('a', 7)
    asked(lab, 'IRG-15', 'alice', f'create {trusted} sip:regroup-preconf@a.test {",".join(both)}', 480, '128')
    create(lab, 'IRG-15', 'alice', trusted, [OPERATIONS['a'], 'sip:shared@b.test'], list(choice))
    select(lab, 'IRG-15', dict.fromkeys(choice, trusted))
    lab.command('alice', 'call')
    lab.wait('IRG-15 a call reaches the members system b named', lambda: in_call(lab, choice))
    lab.check('IRG-15 system b controls no call', not lab.sessions('b'))
    lab.speech('IRG-15', 'dave', ['alice', 'bob', 'carol'])
    released(lab, 'IRG-15')
    lab.command('bob', 'call')
    lab.wait('IRG-16 a call of bob reaches the others', lambda: in_call(lab, choice))
    lab.speech('IRG-16', 'alice', ['bob', 'dave'])
    released(lab, 'IRG-16')
    remove(lab, 'IRG-16', 'bob', trusted)
    # No mutual aid.
    mutual_aid(lab, 'b', 'none')
    restarted(lab, 'IRG-17', servers='b')
    asked(lab, 'IRG-17', 'alice', f'create {regroup("a", 8)} sip:regroup-preconf@a.test {",".join(both)}', 480, '128')
    lab.check('IRG-17 nothing is left of it', not held(lab, 'a') and not held(lab, 'b'))
    mutual_aid(lab, 'b', 'groups')


if __name__ == '__main__':
    InterconnectLab('interconnect-regroup-aid', __doc__).run(body)
