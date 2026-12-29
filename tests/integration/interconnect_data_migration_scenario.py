#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Migration of a user to a partner system with MCPTT, MCVideo and MCData, and back (tools/interconnect-lab.py prepare ...
--migration --mcvideo --mcdata --private-call).

alice of system a migrates to system b with one command: b's MCData server asks a's, as the servers of the other services do
(TS 24.282 clause 7A). There alice exchanges messages and files with users of both systems and with a group of system a,
has b's message store, and takes part with an alias, in a regroup and in ad hoc groups. A message to the ID of system a is refused meanwhile; one that waited when alice left arrives
after the return. When MCData is refused or its server is down, alice migrates without it and is told so. The MCData servers
keep who has migrated through a restart.

Specifications: TS 24.282 V19.7.0, TS 23.282 V19.10.0, TS 24.484 V19.7.0, TS 23.280 V19.10.1 (Rel-19).
"""

import contextlib
import json
import subprocess

import interconnect_data_alias_scenario as aliases
import interconnect_data_regroup_scenario as regroups
from interconnect_data_files_scenario import COMPLETED, downloaded
from interconnect_lab import InterconnectDataLab, USERS

SERVERS = {'mcptt': 'mcptt-server', 'mcvideo': 'mcvideo-server', 'mcdata': 'mcdata-server'}
SHARED = 'sip:shared@a.test'
DELIVERED = 2


# ------------------------------------------------------------------------------
def migration(lab, system, service='mcdata'):
    """Who has migrated, in the status of a system's server."""
    return lab.role_status(system, SERVERS[service]).get('migration') or {}


# ------------------------------------------------------------------------------
def nobody_away(lab, service='mcdata'):
    """No user has migrated, for the servers of both systems."""
    return not migration(lab, 'a', service).get('away') and not migration(lab, 'b', service).get('visitors')


# ------------------------------------------------------------------------------
def in_service(lab, user, system):
    """The user is authorised and affiliated for the three services in the system ("" for the user's own)."""
    status = lab.status(user)
    return (status.get('migrated_to') == system
            and all(status.get(field) for field in ('authorized', 'affiliated', 'mcvideo_authorized', 'mcvideo_affiliated',
                                                    'mcdata_authorized', 'mcdata_affiliated')))  # fmt: skip


# ------------------------------------------------------------------------------
@contextlib.contextmanager
def without(lab, system, stop):
    """The MCData server of a system stopped, or paused (it does not answer)."""
    down, up = ('stop', 'start') if stop else ('pause', 'unpause')
    subprocess.run([*lab.compose(system), down, 'mcdata-server'], check=True, capture_output=True)
    try:
        yield
    finally:
        subprocess.run([*lab.compose(system), up, 'mcdata-server'], check=True, capture_output=True)


# ------------------------------------------------------------------------------
def events(lab, system, name, **fields):
    """How often a system's MCData server logged the event with these fields."""
    log = subprocess.run([*lab.compose(system), 'logs', '--no-log-prefix', 'mcdata-server'], capture_output=True, text=True)
    return sum({'event': name, **fields}.items() <= json.loads(line).items()
               for line in log.stdout.splitlines() if f'"event":"{name}"' in line)  # fmt: skip


# ------------------------------------------------------------------------------
def identity(lab, user, service):
    """A user's ID of a service, as configured."""
    system, role = USERS[user]
    return json.loads((lab.directory / system / f'generated/{role}.json').read_text())[service]['user_id']


# ------------------------------------------------------------------------------
def migrate(lab, label):
    """alice goes to system b with the three services."""
    lab.command('alice', 'migrate b.test')
    lab.wait(f'{label} alice in service in b.test with MCPTT, MCVideo and MCData', lambda: in_service(lab, 'alice', 'b.test'), 60)
    for service in SERVERS:
        primary = identity(lab, 'alice', service)
        expected = dict(partner='b.test', partner_id=identity(lab, 'heidi', service), authorized=True)
        lab.wait(f'{label} {service}: system a knows where {primary} is',
                 lambda service=service, primary=primary, expected=expected:
                 migration(lab, 'a', service).get('away') == {primary: expected})  # fmt: skip
        lab.wait(f'{label} {service}: system b has one visitor',
                 lambda service=service: migration(lab, 'b', service).get('visitors') == 1)  # fmt: skip
    lab.check(f'{label} alice is not told of a missing service',
              not any(f'migration_without_{service}' in lab.status('alice') for service in SERVERS))  # fmt: skip
    sealed = bool(lab.lab.get('xml_protection'))
    lab.check(f'{label} token, MCData ID and profile index of the REGISTER encrypted: {sealed}',
              events(lab, 'b', 'mcdata_migration_register', protected=sealed)
              and not events(lab, 'b', 'mcdata_migration_register', protected=not sealed))  # fmt: skip


# ------------------------------------------------------------------------------
def come_back(lab, label):
    """alice goes back to system a."""
    lab.command('alice', 'return')
    lab.wait(f'{label} alice in service in a.test', lambda: in_service(lab, 'alice', ''), 60)
    for service in SERVERS:
        lab.wait(f'{label} {service}: migrated in neither system', lambda service=service: nobody_away(lab, service))


# ------------------------------------------------------------------------------
def select(lab, label, users, group):
    """The users are affiliated to the group."""
    for user in users:
        lab.command(user, f'mcdata-affiliate {group}')
    lab.wait(f'{label} {", ".join(users)} affiliated to {group}',
             lambda: all(group in (lab.data(user, 'affiliations') or []) for user in users), 30)  # fmt: skip
    if lab.lab['protected']:
        lab.wait(f'{label} and have its key', lambda: all(lab.key_known(user, group) for user in users), 30)


# ------------------------------------------------------------------------------
def messages(lab, label, ids):
    """One-to-one messages and files of alice with a user of either system, and messages in a group of system a. ids: the
    IDs alice and the others have now."""
    for other in ('bob', 'carol'):
        for sender, recipient in (('alice', other), (other, 'alice')):
            text = lab.unique(label.split()[0])
            message = lab.send(f'{label} {sender} to {recipient}: 202', sender, f'sds delivery {ids[recipient]} {text}')
            lab.wait(f'{label} {recipient} has it from {ids[sender]}', lambda: any(
                entry['from'] == ids[sender] for entry in lab.inbox(recipient, text)))
            lab.wait(f'{label} delivered: {sender} is notified', lambda: any(
                entry.get('message_id') == message and entry.get('type') == DELIVERED
                for entry in lab.data(sender, 'notifications') or []))
    for sender, recipient in (('alice', 'carol'), ('bob', 'alice')):
        name, digest = lab.make_file(sender, label.split()[0], 200)
        message = lab.send_file(f'{label} {sender} sends {recipient} a file: 202', sender,
                                f'fd-send completed {ids[recipient]} /tmp/{name}')  # fmt: skip
        lab.wait(f'{label} {recipient} is offered it', lambda: lab.offered(recipient, name))
        if lab.offered(recipient, name).get('state') == 'offered':
            lab.command(recipient, f'fd-accept {message}')
        downloaded(lab, label, recipient, name, digest)
        lab.wait(f'{label} completed: {sender} is notified', lambda: any(
            entry.get('message_id') == message and entry.get('type') == COMPLETED
            for entry in lab.data(sender, 'file_notifications') or []))
    select(lab, label, ('alice', 'carol', 'bob'), SHARED)
    for sender in ('alice', 'carol', 'bob'):
        text = lab.unique(label.split()[0])
        lab.send(f'{label} {sender} to {SHARED}: 202', sender, f'sds-group {SHARED} {text}')
        others = [user for user in ('alice', 'carol', 'bob') if user != sender]
        lab.wait(f'{label} {", ".join(others)} have it from {ids[sender]}', lambda: all(any(
            entry['from'] == ids[sender] for entry in lab.inbox(user, text)) for user in others), 30)


# ------------------------------------------------------------------------------
def refused(lab, label):
    """A one-to-one communication for alice's ID in system a is refused in both systems, and nobody is told where alice is."""
    home = lab.ids['alice']
    for sender in ('carol', 'bob'):
        said = '248 communication forwarding due to migration'
        lab.send(f'{label} a message of {sender} to alice in system a: 480', sender, f'sds {home} lost', 480, said)
        name, _ = lab.make_file(sender, label.split()[0], 100)
        lab.send_file(f'{label} a file likewise', sender, f'fd-send {home} /tmp/{name}', 480, said)
        lab.send_media(f'{label} a message over the media plane likewise', sender, home, 'lost', 480, said)
        lab.command(sender, f'ipcon {home}')
        lab.wait(f'{label} an IP connection likewise', lambda: (lab.data(sender, 'ipconn') or {}).get('status') == 480)
        lab.check(f'{label} {sender} does not learn the ID there',
                  identity(lab, 'heidi', 'mcdata') not in json.dumps(lab.data(sender, 'last_result')))  # fmt: skip


# ------------------------------------------------------------------------------
def undelivered(lab, label):
    """A message waits for alice in the home system: the client has no room for it and says so, and it is to be sent again
    (TS 24.282 clause 12.2.2.1 step 5). Its text."""
    lab.command('alice', 'mcdata-storage full')
    lab.wait(f'{label} alice has no storage left', lambda: lab.data('alice', 'storage_limit') is not None)
    text = lab.unique(label)
    message = lab.send(f'{label} a message to alice', 'carol', f'sds {lab.ids["alice"]} {text}')
    lab.wait(f'{label} undelivered, it waits in system a', lambda: any(
        entry['message_id'] == message for entry in lab.role_status('a', 'mcdata-server')['stored_for_redelivery']), 10)
    return text


# ------------------------------------------------------------------------------
def store(lab, label, there):
    """alice's messages are kept in the message store of the system alice is in; the home one is out of reach (TS 23.282
    clause 7.13.6.2)."""
    lab.command('alice', 'mcdata-msgstore-ctrl enable all-private')
    text = lab.unique(label.split()[0])
    lab.send(f'{label} a message to keep', 'bob', f'sds {there} {text}')
    lab.wait(f'{label} alice has it', lambda: lab.inbox('alice', text))

    def kept():
        lab.command('alice', 'mcdata-msgstore sync')
        return (lab.status('alice').get('msgstore') or {}).get('objects')

    lab.wait(f'{label} it is in the message store of system b', kept, 30)


# ------------------------------------------------------------------------------
def restart(lab, system):
    """Restart a system's MCData server; its clients, which do not notice, sign in to the services again."""
    subprocess.run([*lab.compose(system), 'restart', 'mcdata-server'], check=True, capture_output=True)
    lab.wait(f'MCData server of {system} restarted', lambda: not any('server' not in user for user in
             (lab.role_status(system, 'mcdata-server').get('users') or {}).values()), 60)
    users = [user for user in lab.users if (user == 'alice' or USERS[user][0] == 'b') == (system == 'b')]
    for command, state in (('log-off', True), ('log-on', False)):
        for user in users:
            lab.command(user, command)
        lab.wait(f'MCData server of {system} restarted: {command}',
                 lambda state=state: all(bool(lab.status(user).get('logged_off')) == state for user in users), 30)  # fmt: skip
    lab.wait(f'MCData server of {system} restarted: its clients in service',
             lambda: all(in_service(lab, user, 'b.test' if user == 'alice' else '') for user in users), 60)  # fmt: skip
    lab.check(f'MCData server of {system} restarted: the migration is known in both systems',
              lab.ids['alice'] in migration(lab, 'a').get('away', {}) and migration(lab, 'b').get('visitors') == 1)  # fmt: skip


# ------------------------------------------------------------------------------
def leaves_session(lab, label):
    """alice leaves an SDS session to migrate: it ends for the other user too, one-to-one as it is."""
    lab.command('alice', f'sds-session {lab.ids["carol"]}')
    lab.wait(f'{label} an SDS session with carol', lambda: all(lab.data(user, 'media_session') for user in ('alice', 'carol')))
    migrate(lab, label)
    lab.wait(f'{label} the session has ended for carol', lambda: not lab.data('carol', 'media_session'))


# ------------------------------------------------------------------------------
def adhoc_session(lab, label, caller, others):
    """An ad hoc group session of the caller with two others; its group."""
    lab.command(caller, 'sds-session adhoc=' + ','.join(lab.ids[user] for user in others))
    lab.wait(f'{label} an ad hoc session of {caller}, {" and ".join(others)}',
             lambda: all(lab.data(user, 'media_session') for user in (caller, *others)), 30)  # fmt: skip
    group = lambda: (lab.data(caller, 'media_result') or {}).get('group') or ''  # noqa: E731
    # Over a pre-established session the caller learns it from the answer to the REFER, after the others have joined.
    lab.wait(f'{label} {caller} has the identity of the group', lambda: group().startswith('sip:adhoc-'))
    return group()


# ------------------------------------------------------------------------------
def goes_on(lab, label, sender, receiver):
    """The session of these two goes on; then it is closed."""
    text = lab.unique(label)
    lab.command(sender, f'sds-session send {text}')
    lab.wait(f'{label} the session goes on without alice', lambda: lab.media_received(receiver, text))
    for user in (sender, receiver):
        if lab.data(user, 'media_session'):
            lab.command(user, 'sds-session close')
    lab.wait(f'{label} released', lambda: not any(lab.data(user, 'media_session') for user in (sender, receiver)), 30)


# ------------------------------------------------------------------------------
def leaves_adhoc(lab):
    """TS 24.282 clauses 24.2.4.1.1 step 3, 24.2.4.2.1 step 9 and 24.4.3.2 step 2: alice leaves an ad hoc group session to
    migrate: it goes on, and the others are told, by the ID they know, as the new one is not known yet."""

    def told(user, group):
        entry = dict(group=group, partner_id=lab.ids['alice'], primary_id=lab.ids['alice'])
        return (lab.data(user, 'adhoc_redirections') or []).count(entry) == 1

    label = 'IDM-15 an ordinary leave:'
    group = adhoc_session(lab, label, 'carol', ('alice', 'bob'))
    lab.command('alice', 'sds-session close')
    lab.wait(f'{label} alice is out', lambda: not lab.data('alice', 'media_session'))
    goes_on(lab, label, 'carol', 'bob')
    lab.check(f'{label} nobody is told of a migration', not any(told(user, group) for user in ('carol', 'bob')))

    # Controlled in system b; then in system a, begun by alice over her pre-established session (the server invites nobody
    # to an ad hoc group session over one).
    for label, caller, others, over in (('IDM-13', 'bob', ('alice', 'carol'), False), ('IDM-14', 'alice', ('carol', 'bob'), True)):
        stay = [user for user in (caller, *others) if user != 'alice']
        if over:
            lab.command('alice', 'mcdata-pre-establish')
            lab.wait(f'{label} alice has a pre-established session',
                     lambda: (lab.data('alice', 'pre_session') or {}).get('state') == 'established')  # fmt: skip
        group = adhoc_session(lab, label, caller, others)
        if over:
            lab.check(f'{label} alice in it over the pre-established session',
                      (lab.data('alice', 'pre_session') or {}).get('communication'))  # fmt: skip
        migrate(lab, label)
        lab.wait(f'{label} {" and ".join(stay)} are told, once each',
                 lambda group=group, users=stay: all(told(user, group) for user in users))  # fmt: skip
        goes_on(lab, label, *stay)
        come_back(lab, label)


# ------------------------------------------------------------------------------
def alone(lab, label, reason=''):
    """alice is in system b without MCData, and told so; the other services work."""
    status = lambda field: lab.status('alice').get(field)  # noqa: E731
    lab.wait(f'{label} alice in b.test with MCPTT and MCVideo', lambda: status('migrated_to') == 'b.test' and all(
        status(field) for field in ('authorized', 'affiliated', 'mcvideo_authorized', 'mcvideo_affiliated')), 60)
    lab.wait(f'{label} alice is told that MCData is missing',
             lambda: reason in (status('migration_without_mcdata') or 'none'), 60)  # fmt: skip
    lab.check(f'{label} no MCData', not lab.data('alice', 'authorized'))


# ------------------------------------------------------------------------------
def adhoc(lab, label, caller, colleague, away):
    """alice, listed by the ID of system a in an ad hoc group of the caller's system, is reached in system b, and the
    caller is told so (TS 24.282 clauses 24.3.2.1.2 step 2a and 24.4.2.1.1, the 302)."""

    def told(group):
        return any(entry == dict(group=group, partner_id=away, primary_id=lab.ids['alice'])
                   for entry in lab.data(caller, 'adhoc_redirections') or [])  # fmt: skip

    listed = f'{lab.ids["alice"]},{lab.ids[colleague]}'
    text = lab.unique(label)
    lab.send(f'{label} a message of {caller}: 202', caller, f'sds-adhoc {listed} {text}')
    lab.wait(f'{label} alice and {colleague} have it', lambda: lab.inbox('alice', text) and lab.inbox(colleague, text))
    lab.wait(f'{label} {caller} is told of the ID in system b', lambda: told(lab.inbox('alice', text)[0]['group']))
    lab.command(caller, f'sds-session adhoc={listed}')
    users = (caller, colleague, 'alice')
    lab.wait(f'{label} alice in the session of {caller}', lambda: all(lab.data(user, 'media_session') for user in users), 30)
    lab.wait(f'{label} {caller} is told', lambda: told((lab.data(caller, 'media_result') or {}).get('group')))
    text = lab.unique(label)
    lab.command('alice', f'sds-session send {text}')
    lab.wait(f'{label} a message of alice in it', lambda: all(lab.media_received(user, text) for user in users[:2]))
    for user in users:
        if lab.data(user, 'media_session'):
            lab.command(user, 'sds-session close')
    lab.wait(f'{label} released', lambda: not any(lab.data(user, 'media_session') for user in users), 30)


# ------------------------------------------------------------------------------
@contextlib.contextmanager
def known_as(lab, ids):
    """The users under these IDs."""
    own, lab.ids = lab.ids, ids
    try:
        yield
    finally:
        lab.ids = own


# ------------------------------------------------------------------------------
def alias(lab, label):
    """alice, in system b, takes an alias there, by which carol of system a reaches alice."""
    aliases.hold(lab, label, 'alice', 'duty', 'b')
    aliases.reached(lab, label, 'carol', 'duty', 'b', 'alice')
    aliases.release(lab, label, 'alice', 'duty', 'b')


# ------------------------------------------------------------------------------
def regroup(lab, label):
    """alice, in system b, is in a regroup of users of both systems."""
    identity, users = regroups.regroup('b', 1), ['alice', 'bob', 'carol']
    regroups.create(lab, label, 'bob', identity, 'users=' + ','.join(lab.ids[user] for user in users), users)
    regroups.message(lab, label, 'alice', identity, users)
    regroups.message(lab, label, 'carol', identity, users)
    regroups.remove(lab, label, 'bob', identity)


# ------------------------------------------------------------------------------
def body(lab):
    """The scenario."""
    lab.ready()
    lab.wait('IDM-01 the MCData user profile of alice names b.test',
             lambda: lab.data('alice', 'migratable_systems') == ['b.test'])  # fmt: skip
    waiting = undelivered(lab, 'IDM-02') if lab.storage_limit else None
    for system in ('a', 'b'):  # which alice gives up by migrating
        aliases.hold(lab, 'IDM-03', 'alice', 'duty', system)
    migrate(lab, 'IDM-03')
    lab.wait('IDM-03 alice has neither alias', lambda: not any(aliases.holders(lab, 'duty', system) for system in 'ab'))
    away = dict(lab.ids, alice=identity(lab, 'heidi', 'mcdata'))
    messages(lab, 'IDM-04 alice in system b:', away)
    refused(lab, 'IDM-05')
    store(lab, 'IDM-06', away['alice'])
    adhoc(lab, 'IDM-06a ad hoc group of system b:', 'bob', 'dave', away['alice'])
    adhoc(lab, 'IDM-06b ad hoc group of system a:', 'carol', 'bob', away['alice'])
    with known_as(lab, away):
        alias(lab, 'IDM-06c')
        regroup(lab, 'IDM-06d')
    if waiting:
        lab.check('IDM-07 the waiting message did not follow', not lab.inbox('alice', waiting))
    come_back(lab, 'IDM-07')
    if waiting:
        lab.wait('IDM-07 it arrives after the return', lambda: lab.inbox('alice', waiting), 30)
    messages(lab, 'IDM-08 returned:', lab.ids)
    leaves_adhoc(lab)
    leaves_session(lab, 'IDM-09 out of a session:')
    restart(lab, 'a')
    restart(lab, 'b')
    messages(lab, 'IDM-10 after both restarts:', away)
    come_back(lab, 'IDM-10')

    label = 'IDM-11 MCData of system a does not answer:'
    with without(lab, 'a', stop=False):
        lab.command('alice', 'migrate b.test')
        alone(lab, label, '403')
        lab.command('alice', 'return')
        lab.wait(f'{label} back with MCPTT', lambda: lab.status('alice').get('migrated_to') == ''
                 and lab.status('alice').get('authorized'), 60)  # fmt: skip
    lab.wait(f'{label} alice in service in a.test', lambda: in_service(lab, 'alice', ''), 120)
    lab.wait(f'{label} migrated in neither system',
             lambda: all(nobody_away(lab, service) for service in SERVERS), 40)  # fmt: skip

    label = 'IDM-12 the MCData server of system b is down:'
    with without(lab, 'b', stop=True):
        lab.command('alice', 'migrate b.test')
        alone(lab, label)
    lab.wait(f'{label} MCData follows when it is up again', lambda: in_service(lab, 'alice', 'b.test'), 120)
    lab.check(f'{label} no longer told so', 'migration_without_mcdata' not in lab.status('alice'))
    come_back(lab, label)


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-migration', __doc__).run(body)
