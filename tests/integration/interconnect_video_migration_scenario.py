#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Migration of a user to a partner system with MCPTT and MCVideo, and back (tools/interconnect-lab.py prepare ...
--migration --mcvideo --private-call).

alice of system a migrates to system b with one command: b's MCVideo server asks a's, as the MCPTT servers do (TS 24.281
clause 7A), and she transmits video in groups of both systems. When MCVideo is refused or its server is down, she
migrates with MCPTT alone and is told so. The MCVideo servers keep who has migrated through a restart.

Specifications: TS 24.281 V19.6.0, TS 24.379 V19.7.0, TS 24.484 V19.7.0 (Rel-19).
"""

import contextlib
import json
import subprocess

from interconnect_lab import USERS, InterconnectVideoLab

SERVERS = {'mcptt': 'mcptt-server', 'mcvideo': 'mcvideo-server'}
# The users who are shown each transmission; grace is in the first group too, but accepts them by hand.
GROUPS = {'a': ('sip:operations@a.test', ('alice', 'carol', 'erin')),
          'b': ('sip:operations@b.test', ('alice', 'bob', 'dave', 'frank'))}  # fmt: skip
SHARED = 'sip:shared@a.test'


# ------------------------------------------------------------------------------
def migration(lab, system, service='mcvideo'):
    """Who has migrated, in the status of a system's server."""
    return lab.role_status(system, SERVERS[service]).get('migration') or {}


# ------------------------------------------------------------------------------
def nobody_away(lab, service='mcvideo'):
    """No user has migrated, for the servers of both systems."""
    return not migration(lab, 'a', service).get('away') and not migration(lab, 'b', service).get('visitors')


# ------------------------------------------------------------------------------
def in_service(lab, user, system):
    """The user is authorised and affiliated for both services in the system ("" for the user's own)."""
    status = lab.status(user)
    return (status.get('migrated_to') == system
            and all(status.get(field) for field in ('authorized', 'affiliated', 'mcvideo_authorized', 'mcvideo_affiliated'))
            and (not lab.lab['protected'] or lab.video(user, 'group_key_id')))  # fmt: skip


# ------------------------------------------------------------------------------
def events(lab, system, name, **fields):
    """How often a system's MCVideo server logged the event with these fields."""
    log = subprocess.run([*lab.compose(system), 'logs', '--no-log-prefix', 'mcvideo-server'], capture_output=True, text=True)
    return sum({'event': name, **fields}.items() <= json.loads(line).items()
               for line in log.stdout.splitlines() if f'"event":"{name}"' in line)  # fmt: skip


# ------------------------------------------------------------------------------
@contextlib.contextmanager
def without(lab, system, stop):
    """The MCVideo server of a system stopped, or paused (it does not answer)."""
    down, up = ('stop', 'start') if stop else ('pause', 'unpause')
    subprocess.run([*lab.compose(system), down, 'mcvideo-server'], check=True, capture_output=True)
    try:
        yield
    finally:
        subprocess.run([*lab.compose(system), up, 'mcvideo-server'], check=True, capture_output=True)


# ------------------------------------------------------------------------------
def migrate(lab, label):
    """alice goes to system b with both services."""
    lab.command('alice', 'migrate b.test')
    lab.wait(f'{label} alice in service in b.test with MCPTT and MCVideo', lambda: in_service(lab, 'alice', 'b.test'), 60)
    for service in SERVERS:
        primary, partner = (json.loads((lab.directory / USERS[user][0] / f'generated/{USERS[user][1]}.json').read_text())
                            [service]['user_id'] for user in ('alice', 'heidi'))  # fmt: skip
        expected = dict(partner='b.test', partner_id=partner, authorized=True)
        lab.wait(f'{label} {service}: system a knows {primary} as {partner}',
                 lambda service=service, primary=primary, expected=expected:
                 migration(lab, 'a', service).get('away') == {primary: expected})  # fmt: skip
        lab.wait(f'{label} {service}: system b has one visitor',
                 lambda service=service: migration(lab, 'b', service).get('visitors') == 1)  # fmt: skip
    lab.check(f'{label} alice is not told of a missing service', 'migration_without_mcvideo' not in lab.status('alice'))
    sealed = bool(lab.lab.get('xml_protection'))
    lab.check(f'{label} token, MCVideo ID and profile index of the REGISTER encrypted: {sealed}',
              events(lab, 'b', 'migration_register', protected=sealed)
              and not events(lab, 'b', 'migration_register', protected=not sealed))  # fmt: skip


# ------------------------------------------------------------------------------
def come_back(lab, label):
    """alice goes back to system a."""
    lab.command('alice', 'return')
    lab.wait(f'{label} alice in service in a.test', lambda: in_service(lab, 'alice', ''), 60)
    for service in SERVERS:
        lab.wait(f'{label} {service}: migrated in neither system', lambda service=service: nobody_away(lab, service))


# ------------------------------------------------------------------------------
def group_call(lab, label, group, members):
    """An MCVideo call of the group in which alice and another member transmit."""
    lab.command(members[1], 'mcvideo-call')
    lab.wait(f'{label} {members[1]} calls {group}: alice is in it', lambda: lab.active(*members), 30)
    lab.pictures(label, 'alice', members[1:])
    lab.pictures(label, members[1], ['alice', *members[2:]])
    lab.hang_up(label, *lab.users)


# ------------------------------------------------------------------------------
def select(lab, label, users, group):
    """The users select the group and are affiliated to it."""
    for user in users:
        lab.command(user, f'mcvideo-group {group} affiliate')
    lab.wait(f'{label} {", ".join(users)} affiliated to {group}',
             lambda: all(lab.video(user, 'selected_group') == group and group in lab.video(user, 'affiliations', [])
                         and (not lab.lab['protected'] or lab.video(user, 'group_key_id')) for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def restart(lab, system):
    """Restart a system's MCVideo server; its clients, which do not notice, sign in to the services again."""
    subprocess.run([*lab.compose(system), 'restart', 'mcvideo-server'], check=True, capture_output=True)
    lab.wait(f'MCVideo server of {system} restarted, nobody signed in',
             lambda: lab.role_status(system, 'mcvideo-server').get('authorized_users') == 0, 60)  # fmt: skip
    users = [user for user in lab.users if (user == 'alice' or USERS[user][0] == 'b') == (system == 'b')]
    for command, state in (('log-off', True), ('log-on', False)):
        for user in users:
            lab.command(user, command)
        lab.wait(f'MCVideo server of {system} restarted: {command}',
                 lambda state=state: all(bool(lab.status(user).get('logged_off')) == state for user in users), 30)  # fmt: skip
    lab.wait(f'MCVideo server of {system} restarted: its clients in service',
             lambda: all(in_service(lab, user, 'b.test' if user == 'alice' else '') for user in users), 60)  # fmt: skip
    lab.check(f'MCVideo server of {system} restarted: the migration is known in both systems',
              lab.ids['alice'] in migration(lab, 'a').get('away', {}) and migration(lab, 'b').get('visitors') == 1)  # fmt: skip


# ------------------------------------------------------------------------------
def during_call(lab, label, over_session):
    """alice migrates during a video call of a shared group, and is brought in again in system b (late entry)."""
    select(lab, label, ('alice', 'carol', 'bob'), SHARED)
    lab.command('carol', 'mcvideo-call')
    lab.wait(f'{label} active', lambda: lab.active('alice', 'carol', 'bob'))
    if over_session:
        lab.command('alice', 'mcvideo-hangup')
        lab.wait(f'{label} alice leaves', lambda: lab.video('alice', 'call_state', 'idle') == 'idle')
        lab.command('alice', 'mcvideo-pre-establish')
        lab.wait(f'{label} alice has a pre-established session',
                 lambda: (lab.video('alice', 'pre_session') or {}).get('state') == 'established')  # fmt: skip
        lab.command('alice', 'mcvideo-call')
        lab.wait(f'{label} alice joins again', lambda: lab.active('alice', 'carol', 'bob'))
    lab.command('carol', 'mcvideo-transmit')
    lab.wait(f'{label} carol transmits', lambda: lab.video('carol', 'transmitting'))
    told = events(lab, 'a', 'participant_left', user_id=lab.ids['alice'], reason='migration')
    migrate(lab, label)
    lab.wait(f'{label} system a was told why alice left',
             lambda: events(lab, 'a', 'participant_left', user_id=lab.ids['alice'], reason='migration') == told + 1)  # fmt: skip
    lab.check(f'{label} the call goes on', lab.active('carol', 'bob') and lab.video('carol', 'transmitting'))
    lab.command('alice', f'mcvideo-group {SHARED} affiliate')
    lab.wait(f'{label} late entry of alice', lambda: lab.active('alice', 'carol', 'bob'), 40)
    lab.wait(f'{label} alice sees the transmission',
             lambda: lab.video('alice', 'frames_received', 0) >= 15 and lab.equal_pictures('carol', 'alice') >= 5, 40)  # fmt: skip
    lab.command('carol', 'mcvideo-end')
    lab.wait(f'{label} the transmission ends', lambda: not lab.video('alice', 'transmitter'))
    lab.pictures(label, 'alice', ['carol', 'bob'])
    lab.hang_up(label, 'alice', 'carol', 'bob')
    for user, system in (('carol', 'a'), ('bob', 'b')):
        select(lab, label, (user,), GROUPS[system][0])


# ------------------------------------------------------------------------------
def private_calls(lab, label, heidi):
    """A private call to alice's ID in system a is refused in both systems, one to her ID in system b reaches her, and
    she calls a user of system a."""
    for caller in ('carol', 'bob'):
        lab.refused(f'{label} {caller} is told that alice has migrated', caller, f'mcvideo-private {lab.ids["alice"]}',
                    480, '196 call forwarding due to migration')  # fmt: skip
    for caller, called in (('bob', 'alice'), ('carol', 'alice'), ('alice', 'carol')):
        lab.command(caller, f'mcvideo-private {heidi if called == "alice" else lab.ids[called]} auto')
        lab.wait(f'{label} {caller} calls {called}', lambda caller=caller, called=called: lab.active(caller, called), 30)
        lab.pictures(f'{label} {caller} calls {called}:', caller, [called])
        lab.pictures(f'{label} {caller} calls {called}:', called, [caller])
        lab.hang_up(f'{label} {caller} calls {called}:', caller)


# ------------------------------------------------------------------------------
def adhoc_call(lab, label, caller, other, heidi):
    """An ad hoc call with alice's ID in system a, of a user of either system: alice is invited in system b (TS 24.281
    clause 22.3.2.1.2 step 3a, a 302 with warning 196; clause 22.4.2.1.1)."""
    lab.command(caller, f'mcvideo-adhoc {lab.ids["alice"]} {lab.ids[other]}')
    lab.wait(f'{label} alice and {other} in the call of {caller}', lambda: lab.active(caller, 'alice', other), 30)
    lab.wait(f'{label} {caller} told of the ID in system b',
             lambda: any(entry.get('primary_id') == lab.ids['alice'] and entry.get('partner_id') == heidi
                         for entry in lab.video(caller, 'adhoc_redirections') or []))  # fmt: skip
    lab.pictures(label, caller, ['alice', other])
    lab.pictures(label, 'alice', [caller, other])
    lab.hang_up(label, 'alice', other, caller)


# ------------------------------------------------------------------------------
def alert_group_call(lab, label, heidi):
    """carol's ad hoc group emergency alert reaches alice and bob, and alice migrates: bob, of system b, calls the alert's
    group, a call of system a. alice is invited in system b, and bob is told so through his own server (clause
    22.4.2.1.1, on the 302, step 2)."""
    select(lab, label, ('alice', 'bob'), SHARED)
    # By membership: who is affiliated is determined again every 2 s, and alice no longer is once gone.
    lab.command('carol', f'mcvideo-adhoc-alert member:{SHARED}')
    lab.wait(f'{label} alert of carol confirmed', lambda: lab.video('carol', 'adhoc_alert_state') == 3)
    alert = lab.video('carol', 'adhoc_alert_group')
    lab.wait(f'{label} bob alerted', lambda: alert in (lab.video('bob', 'received_adhoc_alerts') or {}))
    migrate(lab, label)
    lab.command('bob', 'mcvideo-adhoc alert-group')
    lab.wait(f'{label} alice in the call of bob', lambda: lab.active('bob', 'alice', 'carol'), 30)
    lab.wait(f'{label} bob told of the ID in system b',
             lambda: any(entry.get('group') == alert and entry.get('primary_id') == lab.ids['alice']
                         and entry.get('partner_id') == heidi for entry in lab.video('bob', 'adhoc_redirections') or []))  # fmt: skip
    lab.pictures(label, 'bob', ['alice', 'carol'])
    lab.hang_up(label, *lab.users)
    lab.command('carol', 'mcvideo-adhoc-alert cancel')
    lab.wait(f'{label} alert cancelled', lambda: not lab.role_status('a', 'mcvideo-server').get('adhoc_alerts'))
    come_back(lab, label)


# ------------------------------------------------------------------------------
def alone(lab, label, reason=''):
    """alice is in system b with MCPTT alone, and told so."""
    lab.wait(f'{label} alice in b.test with MCPTT', lambda: lab.status('alice').get('migrated_to') == 'b.test'
             and lab.status('alice').get('authorized') and lab.status('alice').get('affiliated'), 60)  # fmt: skip
    lab.wait(f'{label} alice is told that MCVideo is missing',
             lambda: reason in (lab.status('alice').get('migration_without_mcvideo') or 'none'), 60)  # fmt: skip
    lab.check(f'{label} no MCVideo', not lab.video('alice', 'authorized'))


# ------------------------------------------------------------------------------
def body(lab):
    """The scenario."""
    lab.ready()
    lab.wait('IVM-01 the MCVideo user profile of alice names b.test',
             lambda: lab.video('alice', 'migratable_systems') == ['b.test'])  # fmt: skip
    migrate(lab, 'IVM-02')
    group_call(lab, 'IVM-03 a group of system b:', *GROUPS['b'])
    select(lab, 'IVM-04', ('alice', 'carol', 'bob'), SHARED)
    group_call(lab, 'IVM-04 a group of system a:', SHARED, ('alice', 'carol', 'bob'))
    for user, system in (('alice', 'b'), ('carol', 'a'), ('bob', 'b')):
        select(lab, 'IVM-05', (user,), GROUPS[system][0])
    heidi = migration(lab, 'a')['away'][lab.ids['alice']]['partner_id']
    private_calls(lab, 'IVM-05a private:', heidi)
    for caller, other in (('carol', 'bob'), ('bob', 'carol')):
        adhoc_call(lab, f'IVM-05b ad hoc, {caller}:', caller, other, heidi)
    restart(lab, 'a')
    restart(lab, 'b')
    group_call(lab, 'IVM-05 after both restarts:', *GROUPS['b'])
    come_back(lab, 'IVM-06')
    group_call(lab, 'IVM-06 returned:', *GROUPS['a'])
    alert_group_call(lab, 'IVM-06a alert\'s group:', heidi)
    during_call(lab, 'IVM-07 during a call:', False)
    come_back(lab, 'IVM-07')
    during_call(lab, 'IVM-08 during a call over a session:', True)
    come_back(lab, 'IVM-08')

    label = 'IVM-09 MCVideo of system a does not answer:'
    with without(lab, 'a', stop=False):
        lab.command('alice', 'migrate b.test')
        alone(lab, label, '403')
        lab.command('alice', 'return')
        lab.wait(f'{label} back with MCPTT', lambda: lab.status('alice').get('migrated_to') == ''
                 and lab.status('alice').get('authorized'), 60)  # fmt: skip
    lab.wait(f'{label} alice in service in a.test', lambda: in_service(lab, 'alice', ''), 120)
    lab.wait(f'{label} migrated in neither system', lambda: nobody_away(lab) and nobody_away(lab, 'mcptt'), 40)

    label = 'IVM-10 the MCVideo server of system b is down:'
    with without(lab, 'b', stop=True):
        lab.command('alice', 'migrate b.test')
        alone(lab, label)
    lab.wait(f'{label} MCVideo follows when it is up again', lambda: in_service(lab, 'alice', 'b.test'), 120)
    lab.check(f'{label} no longer told so', 'migration_without_mcvideo' not in lab.status('alice'))
    come_back(lab, label)


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-migration', __doc__).run(body)
