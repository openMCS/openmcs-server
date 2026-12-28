#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCData regroups with the groups and users of two interconnected systems (tools/interconnect-lab.py prepare ...
--mcdata): messages and files on them, what a system gives its partner, and restarts.

Specifications: TS 24.282 V19.7.0 (Rel-19) clause 23; TS 23.280 V19.10.1 (Rel-19) clause 10.2.4.
"""

import json
import subprocess

from interconnect_lab import InterconnectDataLab, USERS

OPERATIONS = {system: f'sip:operations@{system}.test' for system in 'ab'}
BOTH = 'groups=' + ','.join(OPERATIONS.values())
DELIVERED = 2


# ------------------------------------------------------------------------------
def regroup(system, number):
    """The identity of a regroup controlled in a system."""
    return f'sip:data-regroup-{number}@{system}.test'


# ------------------------------------------------------------------------------
def held(lab, system, key='regroups'):
    """The regroups a system knows, or its regrouped groups."""
    return lab.role_status(system, 'mcdata-server').get(key) or {}


# ------------------------------------------------------------------------------
def told(lab, user, identity):
    """The user has been told of the regroup."""
    return identity in (lab.data(user, 'regroups') or {})


# ------------------------------------------------------------------------------
def asked(lab, label, user, text, code, warning=''):
    """The user asks for a regroup or its removal, and is answered with this status code and warning."""
    before = lab.data(user, 'regroup_result')
    lab.command(user, f'mcdata-regroup {text}')
    result = lambda: lab.data(user, 'regroup_result') or {}
    lab.wait(f'{label} {user} is answered {code} {warning}'.strip(), lambda: result() != before
             and result().get('status') == code and warning in result().get('warning', ''), 40)  # fmt: skip


# ------------------------------------------------------------------------------
def create(lab, label, user, identity, whom, users):
    """The user regroups groups or users; these users are told, and nobody else, and are affiliated with it."""
    system = USERS[user][0]
    asked(lab, label, user, f'create {identity} sip:regroup-preconf@{system}.test {whom}', 200)
    lab.wait(f'{label} {", ".join(users)} are told of the regroup',
             lambda: all(told(lab, one, identity) is (one in users) for one in lab.users))  # fmt: skip
    lab.wait(f'{label} and affiliated with it in system {system}', lambda: set(
        held(lab, system).get(identity, {}).get('affiliated', [])) == {lab.ids[one] for one in users})
    if lab.lab['protected']:
        lab.wait(f'{label} and have the key of its preconfigured group', lambda: all(
            lab.logged(one, 'group_key_installed', group_id=f'sip:regroup-preconf@{system}.test') for one in users), 30)


# ------------------------------------------------------------------------------
def gone(lab, identity):
    """Neither system nor any user has the regroup."""
    return not any(identity in held(lab, system) for system in 'ab') and not any(
        told(lab, user, identity) for user in lab.users
    )


# ------------------------------------------------------------------------------
def remove(lab, label, user, identity):
    """The user removes the regroup, which nobody then has."""
    asked(lab, label, user, f'remove {identity}', 200)
    lab.wait(f'{label} neither system nor any user has the regroup', lambda: gone(lab, identity))


# ------------------------------------------------------------------------------
def message(lab, label, sender, identity, users):
    """A message on the regroup reaches these users, who notify the sender, and nobody else."""
    text = lab.unique(label)
    sent = lab.send(f'{label} {sender} to the regroup: 202', sender, f'sds-group delivery {identity} {text}')
    others = [user for user in users if user != sender]
    lab.wait(f'{label} {", ".join(others)} have it', lambda: all(any(
        entry['from'] == lab.ids[sender] and entry.get('group') == identity for entry in lab.inbox(user, text))
        for user in others))  # fmt: skip
    lab.wait(f'{label} delivered: {sender} is notified by each', lambda: all(
        DELIVERED in lab.notified(sender, sent, user) for user in others))
    lab.check(f'{label} nobody else has it', not any(lab.inbox(user, text) for user in lab.users if user not in others))


# ------------------------------------------------------------------------------
def media_and_file(lab, label, sender, identity, users):
    """A message over the media plane and a file on the regroup."""
    others = [user for user in users if user != sender]
    text = lab.unique(label)
    lab.send_media(f'{label} {sender} to the regroup over the media plane', sender, f'group={identity}', text)
    lab.wait(f'{label} {", ".join(others)} have it', lambda: all(lab.media_received(user, text) for user in others), 30)
    name, _ = lab.make_file(sender, label, 200)
    lab.send_file(f'{label} a file of {sender}: 202', sender, f'fd-send group={identity} /tmp/{name}')
    lab.wait(f'{label} {", ".join(others)} are offered it', lambda: all(lab.offered(user, name) for user in others))


# ------------------------------------------------------------------------------
def restarted(lab, label, system):
    """The MCData server of a system restarts, and has nothing in memory."""
    before = lab.role_status(system, 'mcdata-server').get('instance_id')
    subprocess.run([*lab.compose(system), 'restart', '-t', '1', 'mcdata-server'], check=True, capture_output=True)
    lab.wait(f'{label} the MCData server of system {system} is back',
             lambda: lab.role_status(system, 'mcdata-server').get('instance_id') not in (None, before))  # fmt: skip


# ------------------------------------------------------------------------------
def mutual_aid(lab, label, system, value):
    """What the partner gets from this system (docs/DEVELOPER_GUIDE.md, "Interconnection"), after a restart."""
    path = lab.directory / system / 'generated/mcdata-server.json'
    config = json.loads(path.read_text())
    for partner in config['mcdata']['interconnection']['partners'].values():
        partner['mutual_aid'] = value
    path.write_text(json.dumps(config, indent=2) + '\n')
    restarted(lab, f'{label} mutual aid "{value}" of system {system}:', system)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    everyone = list(lab.users)
    first = regroup('a', 1)
    asked(lab, 'IDR-01', 'carol', f'create {first} sip:regroup-preconf@a.test {BOTH}', 403, '160')
    # One member of system b is not affiliated to its group yet.
    lab.command('frank', f'mcdata-deaffiliate {OPERATIONS["b"]}')
    lab.wait('IDR-02 frank leaves the group of system b',
             lambda: OPERATIONS['b'] not in (lab.data('frank', 'affiliations') or []))  # fmt: skip
    present = [user for user in everyone if user != 'frank']
    create(lab, 'IDR-02', 'alice', first, BOTH, present)
    lab.check('IDR-02 each system has its own group regrouped', all(
        held(lab, system, 'regrouped_groups') == {OPERATIONS[system]: first} for system in 'ab'))
    lab.send('IDR-03 a message to the regrouped group of system b is refused', 'dave',
             f'sds-group {OPERATIONS["b"]} no', 403, '148')  # fmt: skip
    message(lab, 'IDR-04', 'alice', first, present)
    message(lab, 'IDR-05', 'dave', first, present)
    lab.command('frank', f'mcdata-affiliate {OPERATIONS["b"]}')
    lab.wait('IDR-06 frank comes back to it and is told of the regroup', lambda: told(lab, 'frank', first))
    lab.wait('IDR-06 and affiliated with it in system a',
             lambda: lab.ids['frank'] in held(lab, 'a')[first]['affiliated'])  # fmt: skip
    message(lab, 'IDR-06', 'frank', first, everyone)
    media_and_file(lab, 'IDR-07', 'alice', first, everyone)
    media_and_file(lab, 'IDR-08', 'dave', first, everyone)
    # The partner refuses a group that is regrouped already; nothing of the refused regroup stays.
    other = regroup('b', 9)
    asked(lab, 'IDR-09', 'bob', f'create {other} sip:regroup-preconf@b.test groups=sip:shared@b.test,{OPERATIONS["a"]}', 480)
    lab.wait('IDR-09 system b has its own group free', lambda: 'sip:shared@b.test' not in held(lab, 'b', 'regrouped_groups')
             and other not in held(lab, 'b') and other not in held(lab, 'a'))  # fmt: skip
    asked(lab, 'IDR-10', 'dave', f'remove {first}', 403, '161')
    remove(lab, 'IDR-10', 'bob', first)
    lab.wait('IDR-10 the groups are free', lambda: not any(held(lab, system, 'regrouped_groups') for system in 'ab'))
    if lab.lab.get('protected'):  # the client has no key any more, and sends nothing
        lab.command('dave', f'sds-group {first} no')
        lab.wait('IDR-10 a message to the ended regroup is not sent', lambda: lab.logged(
            'dave', 'client_error', reason=f'no active group key for {first}'))
    else:
        lab.send('IDR-10 a message to the ended regroup is refused', 'dave', f'sds-group {first} no', 404, '163')
    # Users of both systems.
    chosen = ['alice', 'carol', 'bob', 'dave']
    second = regroup('b', 1)
    create(lab, 'IDR-11', 'bob', second, 'users=' + ','.join(lab.ids[user] for user in chosen), chosen)
    message(lab, 'IDR-11', 'bob', second, chosen)
    message(lab, 'IDR-12', 'carol', second, chosen)
    # The controlling system restarts and has no regroup any more: the partner's users are told that it is over.
    restarted(lab, 'IDR-13', 'b')
    lab.wait('IDR-13 all are authorised again', lambda: all(
        lab.data(user, 'authorized') and lab.data(user, 'affiliated') for user in everyone), 60)
    lab.command('carol', f'sds-group {second} no')
    lab.wait('IDR-13 the regroup is over in system a too',
             lambda: second not in held(lab, 'a') and not told(lab, 'alice', second), 40)  # fmt: skip
    # What a system gives its partner.
    third, fourth = regroup('a', 3), regroup('a', 4)
    shared = 'groups=' + OPERATIONS['a'] + ',sip:shared@b.test'
    mutual_aid(lab, 'IDR-14', 'b', 'none')
    asked(lab, 'IDR-14 without mutual aid', 'alice', f'create {third} sip:regroup-preconf@a.test {shared}', 480)
    mutual_aid(lab, 'IDR-15', 'b', 'trusted')
    asked(lab, 'IDR-15 a group system a has no member of', 'alice', f'create {fourth} sip:regroup-preconf@a.test {BOTH}', 480)
    asked(lab, 'IDR-15 a shared one', 'alice', f'create {third} sip:regroup-preconf@a.test {shared}', 200)
    remove(lab, 'IDR-15', 'alice', third)


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-regroup', __doc__).run(body)
