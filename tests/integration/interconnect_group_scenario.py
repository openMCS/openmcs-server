#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Group calls across two interconnected MCPTT systems (tools/interconnect-lab.py prepare ... --private-call; the same
with --protected --key-parameters-iei N and --priority).

Each system has a prearranged and a chat group whose members are alice and carol (system a), bob and dave (system b).
The system of the group's domain controls its calls (TS 24.379 clauses 10.1.1.4 and 10.1.2.4); the other system's GMS
takes the group document, and in a protected lab the group key, from the home GMS (TS 23.280 clause 10.2.7.3, TS 33.180
clause 11.1.2.2).

Specifications: TS 24.379 V19.7.0, TS 23.280 V19.10.1, TS 24.481 V19.3.0, TS 33.180 V19.4.0 (Rel-19).
"""

import json
import subprocess
import time

from interconnect_lab import InterconnectLab

MEMBERS = ('alice', 'carol', 'bob', 'dave')


# ------------------------------------------------------------------------------
def select(lab, label, group, users=MEMBERS):
    """The users select the group and are affiliated to it."""
    for user in users:
        lab.command(user, f'group {group}')
        lab.command(user, 'affiliate')
    lab.wait(f'{label} members of both systems affiliated to {group}',
             lambda: all(lab.status(user).get('group_id') == group and lab.status(user).get('affiliated')
                         for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def in_call(lab, group, users):
    """One call of the group, controlled in the group's own system, active at the users and no others."""
    home = 'a' if group.endswith('@a.test') else 'b'
    sessions = lab.sessions(home)
    return (
        len(sessions) == 1
        and set(sessions[0].get('participants', [])) == {lab.ids[user] for user in users}
        and not lab.sessions('b' if home == 'a' else 'a')
        and all(lab.status(user).get('call_state') == ('active' if user in users else 'idle') for user in MEMBERS)
    )


# ------------------------------------------------------------------------------
def prearranged(lab, label, domain, caller, other):
    """A prearranged call, floor changes across the systems, leaving, late entry and release."""
    group = f'sip:shared@{domain}'
    select(lab, label, group)
    lab.command(caller, 'call')
    lab.wait(f'{label} {caller} calls the group: active in both systems', lambda: in_call(lab, group, MEMBERS))
    for talker, recording in ((caller, 'alpha.wav'), (other, 'bravo.wav')):
        lab.speech(label, talker, [user for user in MEMBERS if user != talker], recording)
    for user in ('carol', 'dave'):
        lab.command(user, 'hangup')
    lab.wait(f'{label} a member of each system leaves', lambda: in_call(lab, group, (caller, other)))
    for user in ('carol', 'dave'):
        lab.command(user, 'rejoin')
    lab.wait(f'{label} both rejoin', lambda: in_call(lab, group, MEMBERS))
    lab.speech(label, other, [user for user in MEMBERS if user != other])
    for user in ('carol', 'dave', other):
        lab.command(user, 'hangup')
    lab.wait(f'{label} released', lab.idle)


# ------------------------------------------------------------------------------
def late_entry(lab, label, domain, caller):
    """A member of the partner system who affiliates during the call is brought in."""
    group = f'sip:shared@{domain}'
    lab.command('dave', 'deaffiliate')
    lab.wait(f'{label} dave not affiliated', lambda: not lab.status('dave').get('affiliated'))
    lab.command(caller, 'call')
    lab.wait(f'{label} a call without dave', lambda: in_call(lab, group, ('alice', 'carol', 'bob')))
    lab.command('dave', 'affiliate')
    lab.wait(f'{label} dave enters late', lambda: in_call(lab, group, MEMBERS), 30)
    lab.speech(label, 'dave', ['alice', 'carol', 'bob'])
    for user in ('carol', 'dave', 'bob', 'alice'):
        if lab.status(user).get('call_state') != 'idle':
            lab.command(user, 'hangup')
    lab.wait(f'{label} released', lab.idle)


# ------------------------------------------------------------------------------
def chat(lab, label, domain):
    """A chat group call joined from both systems."""
    group = f'sip:shared-chat@{domain}'
    select(lab, label, group)
    for user in ('alice', 'bob', 'dave'):
        lab.command(user, 'chat')
    lab.wait(f'{label} joined from both systems', lambda: in_call(lab, group, ('alice', 'bob', 'dave')))
    lab.speech(label, 'alice', ['bob', 'dave'])
    lab.speech(label, 'bob', ['alice', 'dave'], 'bravo.wav')
    for user in ('alice', 'bob', 'dave'):
        lab.command(user, 'hangup')
    lab.wait(f'{label} released', lab.idle)


# ------------------------------------------------------------------------------
def priority(lab, label, domain, caller):
    """An emergency and an imminent peril call, shown to the members of both systems."""
    group = f'sip:shared@{domain}'
    select(lab, label, group)
    for kind in ('emergency', 'imminent'):
        lab.command(caller, f'call {kind}')
        lab.wait(f'{label} {kind} call of {caller} in both systems', lambda: in_call(lab, group, MEMBERS))
        lab.wait(f'{label} every member is told of the {kind}',
                 lambda value=kind: all(lab.status(user).get('priority') == value for user in MEMBERS))  # fmt: skip
        lab.speech(f'{label} {kind}', caller, [user for user in MEMBERS if user != caller])
        lab.command(caller, f'{kind} off')
        lab.wait(f'{label} {kind} cancelled at every member',
                 lambda: all(lab.status(user).get('priority') == 'normal' for user in MEMBERS))  # fmt: skip
        for user in ('carol', 'dave', 'bob', 'alice'):
            if lab.status(user).get('call_state') != 'idle':
                lab.command(user, 'hangup')
        lab.wait(f'{label} {kind} call released', lab.idle)


# ------------------------------------------------------------------------------
def shared_key(lab, users):
    """The GMK-ID that all the users hold for their group; None while they differ or one has none."""
    held = {lab.status(user).get('group_key_id') for user in users}
    return held.pop() or None if len(held) == 1 else None


# ------------------------------------------------------------------------------
def members_at_home(lab, members):
    """Change the members of shared@a.test at its home GMS, which starts again with them."""
    path = lab.directory / 'a/generated/site.json'
    site = json.loads(path.read_text())
    group = next(group for group in site['groups'] if group['id'] == 'sip:shared@a.test')
    group['members'] = [lab.ids[user] for user in members]
    path.write_text(json.dumps(site, indent=2) + '\n')
    subprocess.run(lab.compose('a') + ['restart', 'gms'], check=True, capture_output=True)


# ------------------------------------------------------------------------------
def selectable(lab, user, group):
    """The user selects the group and is affiliated to it; one refused is to ask again."""
    lab.command(user, f'group {group}')
    time.sleep(1)
    status = lab.status(user)
    return status.get('affiliated') and status.get('group_id') == group


# ------------------------------------------------------------------------------
def rekey(lab, label):
    """A membership change at the home GMS gives the members of both systems a new key, and the one who left none
    (TS 33.180 clauses 5.7.2 and 11.1.2.2)."""
    select(lab, label, 'sip:shared@a.test')
    lab.wait(f'{label} the members of both systems hold the same group key', lambda: shared_key(lab, MEMBERS), 30)
    first, rest = shared_key(lab, MEMBERS), ('alice', 'carol', 'bob')
    try:
        members_at_home(lab, rest)
        lab.wait(f'{label} dave removed: a new key in both systems',
                 lambda: shared_key(lab, rest) not in (None, first), 60)  # fmt: skip
        second = shared_key(lab, rest)
        lab.wait(f'{label} dave has deleted the group key and got no other',
                 lambda: lab.last_event('dave', 'group_key_', 'sip:shared@a.test') == 'group_key_deleted')  # fmt: skip
        lab.command('alice', 'call')
        lab.wait(f'{label} a call without dave', lambda: in_call(lab, 'sip:shared@a.test', rest))
        lab.speech(label, 'bob', ['alice', 'carol'])
        for user in ('carol', 'bob'):
            lab.command(user, 'hangup')
        lab.wait(f'{label} released', lab.idle)
    finally:
        members_at_home(lab, MEMBERS)
    # Refused until the GMS of dave's system has the member list from the home GMS again.
    lab.wait(f'{label} dave back: may select the group', lambda: selectable(lab, 'dave', 'sip:shared@a.test'), 30)
    select(lab, f'{label} dave back:', 'sip:shared@a.test')
    lab.wait(f'{label} dave back: a third key in both systems',
             lambda: shared_key(lab, MEMBERS) not in (None, first, second), 60)  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    prearranged(lab, 'IGC-01', 'a.test', 'alice', 'bob')
    late_entry(lab, 'IGC-02', 'a.test', 'alice')
    prearranged(lab, 'IGC-03', 'b.test', 'alice', 'bob')
    prearranged(lab, 'IGC-04', 'a.test', 'bob', 'alice')
    chat(lab, 'IGC-05', 'a.test')
    chat(lab, 'IGC-06', 'b.test')
    site = json.loads((lab.directory / 'a/generated/site.json').read_text())
    if site['groups'][0].get('priority_policy'):
        priority(lab, 'IGC-07', 'a.test', 'alice')
        priority(lab, 'IGC-08', 'a.test', 'bob')
    if site['groups'][0]['protect_media']:
        rekey(lab, 'IGC-09')


if __name__ == '__main__':
    InterconnectLab('interconnect-group-call', __doc__).run(body)
