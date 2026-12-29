#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Migration of an MCPTT user to a partner system and back (tools/interconnect-lab.py prepare ... --migration
--private-call; the same with --protected --key-parameters-iei N).

alice of system a migrates to system b, where her account has no password: her client gets b's tokens with a security
token of a's IdMS (TS 33.180 clause 5.1.4.2), b's server asks a's whether she may (TS 24.379 clauses 7A.3 and 7A.6), and
she takes part in groups of both systems. A private call to her ID in a, from either system, is redirected to her
ID in b (TS 24.379 clause 11.1.1.3.2 step 4a). Both servers keep who has migrated through a restart; her return ends it.

Specifications: TS 24.379 V19.7.0, TS 23.280 V19.10.1, TS 24.484 V19.7.0, TS 33.180 V19.4.0 (Rel-19).
"""

import json
import subprocess

from interconnect_lab import USERS, InterconnectLab

ALICE, HEIDI = 'sip:alice.mcptt@a.test', 'sip:heidi.mcptt@b.test'
SHARED = 'sip:shared@a.test'
GROUPS = {'a': ('sip:operations@a.test', ('alice', 'carol', 'erin', 'grace')),
          'b': ('sip:operations@b.test', ('alice', 'bob', 'dave', 'frank'))}  # fmt: skip


# ------------------------------------------------------------------------------
def migration(lab, system):
    """Who has migrated, in the status of a system's MCPTT server."""
    return lab.role_status(system, 'mcptt-server').get('migration') or {}


# ------------------------------------------------------------------------------
def in_service(lab, user, system):
    """The user is authorised and affiliated in the system ("" for the user's own)."""
    status = lab.status(user)
    return status.get('migrated_to') == system and status.get('authorized') and status.get('affiliated')


# ------------------------------------------------------------------------------
def has_alias(lab, system, alias):
    """Whether alice's ID in system a has activated the system's functional alias."""
    return ALICE in (lab.role_status(system, 'mcptt-server').get('functional_aliases') or {}).get(alias, [])


# ------------------------------------------------------------------------------
def group_call(lab, label, system):
    """A call of the system's group in which alice and another member speak."""
    group, members = GROUPS[system]
    lab.command('alice', 'call')
    lab.wait(f'{label} alice calls {group}',
             lambda: all(lab.status(user).get('call_state') == 'active' for user in members))  # fmt: skip
    lab.speech(label, 'alice', members[1:])
    lab.speech(label, members[1], ['alice', *members[2:]], 'bravo.wav')
    lab.command('alice', 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def restart(lab, system):
    """Restart a system's MCPTT server; the clients in it, which do not notice, sign in to the service again."""
    subprocess.run([*lab.compose(system), 'restart', 'mcptt-server'], check=True, capture_output=True)
    lab.wait(f'server of {system} restarted, nobody signed in',
             lambda: lab.role_status(system, 'mcptt-server').get('authorized_users') == 0, 60)  # fmt: skip
    # alice is in system b.
    users = [user for user in lab.users if (user == 'alice' or USERS[user][0] == 'b') == (system == 'b')]
    for command, state in (('log-off', True), ('log-on', False)):
        for user in users:
            lab.command(user, command)
        lab.wait(f'server of {system} restarted: {command} of {", ".join(users)}',
                 lambda state=state: all(bool(lab.status(user).get('logged_off')) == state for user in users), 30)  # fmt: skip
    lab.wait(f'server of {system} restarted: its clients in service',
             lambda: all(in_service(lab, user, 'b.test' if user == 'alice' else '') for user in users), 60)  # fmt: skip


# ------------------------------------------------------------------------------
def migrate(lab, label):
    """alice goes to system b."""
    lab.command('alice', 'migrate b.test')
    lab.wait(f'{label} alice in service in b.test, without a password there',
             lambda: in_service(lab, 'alice', 'b.test'), 40)  # fmt: skip
    lab.wait(f'{label} system a knows that alice is authorised in b.test',
             lambda: migration(lab, 'a').get('away', {}).get(ALICE, {}).get('authorized'))  # fmt: skip
    lab.wait(f'{label} as {HEIDI}', lambda: {'partner': 'b.test', 'partner_id': HEIDI}.items()
             <= migration(lab, 'a').get('away', {}).get(ALICE, {}).items())  # fmt: skip
    lab.wait(f'{label} system b has one visitor', lambda: migration(lab, 'b').get('visitors') == 1)
    log = subprocess.run([*lab.compose('b'), 'logs', '--no-log-prefix', 'mcptt-server'], capture_output=True, text=True)
    registers = [line for line in log.stdout.splitlines() if 'migration_register' in line and '"protected"' in line]
    expected = str(bool(lab.lab.get('xml_protection'))).lower()
    lab.check(f'{label} token, MCPTT ID and profile index of the REGISTER encrypted: {expected}',
              registers and all(f'"protected":{expected}' in line.replace(' ', '') for line in registers))  # fmt: skip


# ------------------------------------------------------------------------------
def come_back(lab, label):
    """alice goes back to system a."""
    lab.command('alice', 'return')
    lab.wait(f'{label} alice in service in a.test', lambda: in_service(lab, 'alice', ''), 40)
    lab.wait(f'{label} no longer migrated in either system',
             lambda: not migration(lab, 'a').get('away') and not migration(lab, 'b').get('visitors'))  # fmt: skip


# ------------------------------------------------------------------------------
def redirected(lab, label, caller):
    """A private call to alice's ID in system a reaches her in system b."""
    lab.command(caller, f'private {ALICE} manual')
    lab.wait(f'{label} alice is called by {caller}', lambda: lab.status('alice').get('call_state') == 'ringing')
    lab.command('alice', 'answer')
    lab.wait(f'{label} {caller} calls {ALICE} and is connected to {HEIDI}',
             lambda: all(lab.status(user).get('call_state') == 'active' for user in (caller, 'alice'))
             and lab.status(caller).get('private_peer') == HEIDI)  # fmt: skip
    forwarding = lab.status(caller).get('last_forwarding') or {}
    lab.check(f'{label} as the user has migrated', forwarding.get('reason') == 'migrated' and forwarding.get('by') == ALICE)
    lab.speech(label, caller, ['alice'])
    lab.speech(label, 'alice', [caller], 'bravo.wav')
    lab.command(caller, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def first_to_answer(lab, caller, other):
    """A first-to-answer call to alice's ID in system a and another user: the other one is called, and the caller is
    asked to call alice in system b only when that user declines."""
    label = f'first to answer, {caller}:'
    for answers in (True, False):
        lab.command(caller, f'first-to-answer {ALICE} {lab.ids[other]}')
        lab.wait(f'{label} {other} rings', lambda: lab.status(other).get('call_state') == 'ringing')
        lab.command(other, 'answer' if answers else 'reject')
        if answers:
            lab.wait(f'{label} {other} answers', lambda: active(lab, (caller, other)))
            lab.check(f'{label} alice is not called', lab.status('alice').get('call_state') == 'idle')
        else:
            lab.wait(f'{label} {other} declines: alice is called', lambda: lab.status('alice').get('call_state') == 'ringing')
            lab.command('alice', 'answer')
            lab.wait(f'{label} connected to {HEIDI}', lambda: active(lab, (caller, 'alice'))
                     and lab.status(caller).get('private_peer') == HEIDI)  # fmt: skip
        lab.command(caller, 'hangup')
        lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def adhoc_call(lab, caller, other):
    """An ad hoc group call with alice's ID in system a, of a user of either system: alice is invited in system b (TS
    24.379 clause 17.3.2.1.2 step 3a, a 302 with warning 191; clause 17.4.2.1.1)."""
    label = f'ad hoc, {caller}:'
    lab.command(caller, f'adhoc {ALICE} {lab.ids[other]}')
    lab.wait(f'{label} alice and {other} in the call', lambda: active(lab, (caller, 'alice', other)))
    lab.wait(f'{label} {caller} told of the ID in system b',
             lambda: any(entry.get('primary_id') == ALICE and entry.get('partner_id') == HEIDI
                         for entry in lab.status(caller).get('adhoc_redirections') or []))  # fmt: skip
    lab.speech(label, caller, ['alice', other])
    lab.speech(label, 'alice', [caller, other], 'bravo.wav')
    lab.command(caller, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def alert_group_call(lab):
    """alice migrates after an ad hoc group emergency alert of system a. A user of system b calls the alert's group: she
    is invited in system b, and that caller, whose call system a controls, is told so through system b (TS 24.379
    clause 17.4.2.1.1, on the 302, step 2)."""
    label = 'alert\'s group:'
    select(lab, label, ('alice', 'bob'), SHARED)
    # By membership: who is affiliated is determined again every 2 s, and alice no longer is once gone.
    lab.command('carol', f'adhoc-alert member:{SHARED}')
    lab.wait(f'{label} alert of carol confirmed',
             lambda: lab.status('carol').get('adhoc_alert_state', '').startswith('AH-MEA 3'))  # fmt: skip
    alert = lab.status('carol')['adhoc_alert_group']
    lab.wait(f'{label} bob alerted', lambda: alert in (lab.status('bob').get('received_adhoc_alerts') or {}))
    migrate(lab, label)
    lab.command('bob', 'adhoc emergency alert-group')
    lab.wait(f'{label} alice in the call of bob', lambda: active(lab, ('bob', 'alice', 'carol')), 30)
    lab.wait(f'{label} bob told of the ID in system b',
             lambda: any(entry.get('group') == alert and entry.get('primary_id') == ALICE and entry.get('partner_id') == HEIDI
                         for entry in lab.status('bob').get('adhoc_redirections') or []))  # fmt: skip
    lab.speech(label, 'bob', ['alice', 'carol'])
    lab.command('bob', 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)
    lab.command('carol', 'adhoc-alert cancel')
    lab.wait(f'{label} alert cancelled', lambda: not lab.role_status('a', 'mcptt-server').get('adhoc_alerts'))
    come_back(lab, label)


# ------------------------------------------------------------------------------
def left_to_migrate(lab):
    """How often the server of system a was told that alice left a call to migrate (TS 24.379 clause 6.2.4)."""
    log = subprocess.run([*lab.compose('a'), 'logs', '--no-log-prefix', 'mcptt-server'], capture_output=True, text=True)
    return sum(line.startswith('{') and {'event': 'participant_left', 'user_id': ALICE, 'reason': 'migration'}.items()
               <= json.loads(line).items() for line in log.stdout.splitlines())  # fmt: skip


# ------------------------------------------------------------------------------
def select(lab, label, users, group):
    """The users select the group and are affiliated to it."""
    for user in users:
        lab.command(user, f'group {group}')
        lab.command(user, 'affiliate')
    lab.wait(f'{label} {", ".join(users)} affiliated to {group}',
             lambda: all(lab.status(user).get('group_id') == group and lab.status(user).get('affiliated')
                         for user in users), 30)  # fmt: skip
    if lab.lab['protected']:
        lab.wait(f'{label} and have its key', lambda: all(lab.key_known(user, group) for user in users), 30)


# ------------------------------------------------------------------------------
def active(lab, users):
    """The users are in a call."""
    return all(lab.status(user).get('call_state') == 'active' for user in users)


# ------------------------------------------------------------------------------
def home_group(lab):
    """alice, in system b, in a group of system a."""
    select(lab, 'home group:', ('alice', 'carol', 'bob'), SHARED)
    lab.command('carol', 'call')
    lab.wait('home group: carol calls it', lambda: active(lab, ('alice', 'carol', 'bob')))
    lab.speech('home group:', 'alice', ['carol', 'bob'])
    lab.command('carol', 'hangup')
    lab.wait('home group: released', lab.idle, 30)


# ------------------------------------------------------------------------------
def during_call(lab):
    """alice migrates during a call of a group of system a, and joins it again from system b (TS 23.280 clause
    10.16.2)."""
    select(lab, 'during a call:', ('alice', 'carol', 'bob'), SHARED)
    lab.command('alice', 'pre-establish')
    lab.wait('during a call: alice has a pre-established session',
             lambda: (lab.status('alice').get('pre_session') or {}).get('state') == 'established')  # fmt: skip
    lab.command('carol', 'call')
    lab.wait('during a call: active', lambda: active(lab, ('alice', 'carol', 'bob')))
    told = left_to_migrate(lab)
    migrate(lab, 'during a call:')
    lab.wait('during a call: the REFER of alice says why', lambda: left_to_migrate(lab) == told + 1)
    lab.check('during a call: it goes on', active(lab, ('carol', 'bob')))
    if not lab.all_groups:
        lab.check('during a call: without alice', lab.status('alice').get('call_state') == 'idle')
    select(lab, 'during a call:', ('alice',), SHARED)
    lab.wait('during a call: late entry of alice', lambda: active(lab, ('alice', 'carol', 'bob')))
    lab.speech('during a call:', 'carol', ['alice', 'bob'])
    lab.command('carol', 'hangup')
    lab.wait('during a call: released', lab.idle, 30)
    for user, group in (('carol', GROUPS['a'][0]), ('bob', GROUPS['b'][0])):
        select(lab, 'during a call:', (user,), group)


# ------------------------------------------------------------------------------
def refused(lab):
    """System a's server does not answer b's: b refuses the service after ten seconds, and the client goes back."""
    subprocess.run([*lab.compose('a'), 'pause', 'mcptt-server'], check=True, capture_output=True)
    try:
        lab.command('alice', 'migrate b.test')
        lab.wait('no answer: alice refused in b.test, back to a.test',
                 lambda: '403' in (lab.status('alice').get('migration_error') or ''), 60)  # fmt: skip
    finally:
        subprocess.run([*lab.compose('a'), 'unpause', 'mcptt-server'], check=True, capture_output=True)
    lab.wait('no answer: alice in service in a.test', lambda: in_service(lab, 'alice', ''), 90)
    lab.wait('no answer: migrated in neither system',
             lambda: not migration(lab, 'a').get('away') and not migration(lab, 'b').get('visitors'))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The scenario."""
    lab.ready()
    lab.wait('the user profile of alice names b.test',
             lambda: lab.status('alice').get('migratable_systems') == ['b.test'])  # fmt: skip
    lab.command('carol', 'migrate b.test')
    lab.wait('carol may not migrate', lambda: 'does not allow' in (lab.status('carol').get('last_error') or ''))
    lab.check('carol stays', in_service(lab, 'carol', ''))

    # Functional aliases of both systems, which alice gives up by migrating.
    aliases = {system: f'sip:patrol.alias@{system}.test' for system in ('a', 'b')}
    lab.command('alice', f'fa activate {aliases["a"]} {aliases["b"]}')
    lab.wait('migrated: alice has an alias of each system', lambda: all(has_alias(lab, *entry) for entry in aliases.items()))
    lab.command('carol', 'call')
    lab.wait('migrated: alice in a call of system a', lambda: active(lab, ('alice', 'carol')))
    migrate(lab, 'migrated:')
    lab.wait('migrated: alice has neither alias', lambda: not any(has_alias(lab, *entry) for entry in aliases.items()))
    lab.wait('migrated: the BYE of alice says why', lambda: left_to_migrate(lab) == 1)
    lab.command('carol', 'hangup')
    lab.wait('migrated: the call released', lab.idle, 30)
    group_call(lab, 'migrated:', 'b')
    for caller in ('carol', 'bob'):
        redirected(lab, 'redirected:', caller)
    first_to_answer(lab, 'carol', 'dave')
    first_to_answer(lab, 'bob', 'dave')
    adhoc_call(lab, 'carol', 'erin')
    adhoc_call(lab, 'bob', 'dave')
    home_group(lab)
    for user, system in (('alice', 'b'), ('carol', 'a'), ('bob', 'b')):
        select(lab, 'migrated:', (user,), GROUPS[system][0])
    restart(lab, 'a')
    restart(lab, 'b')
    lab.wait('restarted: the migration is known in both systems',
             lambda: ALICE in migration(lab, 'a').get('away', {}) and migration(lab, 'b').get('visitors') == 1)  # fmt: skip

    come_back(lab, 'returned:')
    group_call(lab, 'returned:', 'a')
    during_call(lab)
    come_back(lab, 'again:')
    alert_group_call(lab)
    refused(lab)


if __name__ == '__main__':
    InterconnectLab('interconnect-migration', __doc__).run(body)
