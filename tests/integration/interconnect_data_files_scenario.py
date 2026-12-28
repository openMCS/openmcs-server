#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Files and IP connectivity between two interconnected MCData systems (tools/interconnect-lab.py prepare ... --mcdata).

A file sent over HTTP is held by the content server of the sender's system; a user of the partner system has a link of the
own content server, which fetches the file at the first download and drops its copy when the file goes (reference point
MCData-FD-6, TS 23.282 clause 6.6.3.1.4; the requests between the content servers are this product's own). Also: files over
the media plane (TS 24.282 clause 10.2.5) and IP connectivity (clause 20). In a protected lab a one-to-one file is
end-to-end protected by a PCK made for the recipient's KMS (TS 33.180 clauses 5.2.8.2 and 8.3).

Specifications: TS 24.282 V19.7.0, TS 24.582 V19.0.0, TS 23.282 V19.10.0, TS 33.180 V19.4.0 (Rel-19).
"""

import json

from interconnect_data_group_scenario import affiliate
from interconnect_lab import InterconnectDataLab, USERS

# TS 24.282 tables 15.2.6-1 and 15.2.22-1.
ACCEPTED, REJECTED, COMPLETED, DEFERRED = 1, 2, 3, 4


# ------------------------------------------------------------------------------
def downloaded(lab, label, user, name, digest):
    """A user has the file, unchanged."""
    lab.wait(f'{label} {user} has downloaded it', lambda: lab.offered(user, name).get('state') == 'downloaded')
    _, role = USERS[user]
    lab.check(f'{label} unchanged', lab.in_client(user, 'sha256sum', f'/artifacts/{role}/downloads/{name}').split()[0] == digest)


# ------------------------------------------------------------------------------
def own_link(lab, label, system, user, name):
    """The link a user has is of a copy in the own system's content server."""
    copy = lab.stored(system).get(name, {})
    lab.check(f'{label} the link is one of system {system}, which has fetched the file',
              bool(copy.get('partner')) and copy['id'] in lab.offered(user, name).get('file_url', '')
              and copy['fetched'])  # fmt: skip


# ------------------------------------------------------------------------------
def one_to_one(lab):
    """Files over HTTP from one user to another, both ways."""
    for label, sender, recipient, there in (('IDF-01', 'carol', 'bob', 'b'), ('IDF-02', 'dave', 'alice', 'a')):
        name, digest = lab.make_file(sender, label)
        message = lab.send_file(f'{label} {sender} sends {recipient} a file: 202', sender,
                                f'fd-send completed {lab.ids[recipient]} /tmp/{name}')  # fmt: skip
        lab.wait(f'{label} {recipient} is offered it', lambda: lab.offered(recipient, name).get('state') == 'offered')
        lab.command(recipient, f'fd-accept {message}')
        downloaded(lab, label, recipient, name, digest)
        own_link(lab, label, there, recipient, name)
        if lab.lab['protected']:
            lab.check(f'{label} it was protected by the key shared with the sender', lab.offered(recipient, name).get('protected'))
            lab.check(f'{label} the PCK is made for the KMS of the partner system, named in a KMS Redirect Response',
                      (lab.data(sender, 'last_krr') or {}).get('target') == lab.ids[recipient])  # fmt: skip
        lab.wait(f'{label} accepted and completed: the notifications cross back',
                 lambda: {ACCEPTED, COMPLETED} <= lab.file_notices(sender, message, recipient))  # fmt: skip
        lab.command(sender, f'fd-cancel {message}')
        lab.wait(f'{label} released by {sender}: gone in both systems',
                 lambda: all(name not in lab.stored(system) for system in ('a', 'b')))  # fmt: skip

    name, digest = lab.make_file('alice', 'IDF-03', 200)
    message = lab.send_file('IDF-03 a mandatory download', 'alice', f'fd-send mandatory completed {lab.ids["bob"]} /tmp/{name}')
    downloaded(lab, 'IDF-03', 'bob', name, digest)
    lab.wait('IDF-03 completed', lambda: COMPLETED in lab.file_notices('alice', message, 'bob'))

    name, _ = lab.make_file('carol', 'IDF-04')
    message = lab.send_file('IDF-04 a file to refuse', 'carol', f'fd-send {lab.ids["bob"]} /tmp/{name}')
    lab.wait('IDF-04 offered', lambda: lab.offered('bob', name))
    lab.command('bob', f'fd-reject {message}')
    lab.wait('IDF-04 the notification crosses back', lambda: REJECTED in lab.file_notices('carol', message, 'bob'))
    lab.wait('IDF-04 refused by its only recipient: gone in both systems',
             lambda: all(name not in lab.stored(system) for system in ('a', 'b')))  # fmt: skip

    name, _ = lab.make_file('carol', 'IDF-05')
    message = lab.send_file('IDF-05 a file available for 3 seconds', 'carol', f'fd-send available=3 {lab.ids["bob"]} /tmp/{name}')
    lab.wait('IDF-05 offered, and no longer available', lambda: lab.offered('bob', name).get('state') == 'expired', 30)
    lab.wait('IDF-05 gone in both systems', lambda: all(name not in lab.stored(system) for system in ('a', 'b')))


# ------------------------------------------------------------------------------
def refusals(lab):
    """The answers of the partner system reach the sender."""
    name, _ = lab.make_file('erin', 'IDF-06', 100)
    lab.send_file('IDF-06 a user who does not accept the sender: 403 with warning 230', 'erin',
                  f'fd-send {lab.ids["dave"]} /tmp/{name}', 403, '230')  # fmt: skip
    name, _ = lab.make_file('carol', 'IDF-06', 100)
    lab.send_file('IDF-06 an unknown user: 404', 'carol', f'fd-send sip:nobody.mcdata@b.test /tmp/{name}', 404)


# ------------------------------------------------------------------------------
def group(lab, label, group_id, sender, own, partner, home):
    """A file over HTTP to a group: own and partner are the other member of the sender's system and one of the other's;
    home is the system of the group."""
    affiliate(lab, label, group_id)
    name, digest = lab.make_file(sender, label)
    message = lab.send_file(f'{label} {sender} sends {group_id} a file: 202', sender,
                            f'fd-send completed group={group_id} /tmp/{name}')  # fmt: skip
    others = [user for user in ('alice', 'carol', 'bob', 'dave') if user != sender]
    lab.wait(f'{label} every other member is offered it', lambda: all(lab.offered(user, name) for user in others))
    lab.check(f'{label} {own} has the link of the file itself',
              lab.offered(own, name)['file_url'] == lab.data(sender, 'files_sent')[-1]['file_url'])  # fmt: skip
    for user in (own, partner):
        lab.command(user, f'fd-accept {message}')
        downloaded(lab, label, user, name, digest)
    last = next(user for user in others if user not in (own, partner))
    lab.command(last, f'fd-defer {message}')
    lab.wait(f'{label} completed twice and deferred once: the notifications reach {sender}', lambda: (
        COMPLETED in lab.file_notices(sender, message, own) and COMPLETED in lab.file_notices(sender, message, partner)
        and DEFERRED in lab.file_notices(sender, message, last)), 30)  # fmt: skip
    lab.command(last, 'fd-deferred list')
    lab.wait(f'{label} the deferred file is in the list {last} asks for', lambda: any(
        entry.get('message_id') == message for entry in lab.data(last, 'deferred_list') or []))
    lab.command(last, f'fd-accept {message}')
    downloaded(lab, label, last, name, digest)
    lab.command(sender, f'fd-cancel {message}')
    lab.wait(f'{label} released by {sender} at the group\'s server in system {home}: gone in both systems',
             lambda: all(name not in lab.stored(system) for system in ('a', 'b')))  # fmt: skip


# ------------------------------------------------------------------------------
def media_plane(lab):
    """Files over the media plane."""
    for label, sender, target, recipients in (
            ('IDF-09', 'alice', lab.ids['dave'], ['dave']), ('IDF-10', 'dave', lab.ids['carol'], ['carol']),
            ('IDF-11', 'alice', 'group=sip:shared@b.test', ['carol', 'bob', 'dave']),
            ('IDF-12', 'alice', 'group=sip:shared@a.test', ['carol', 'bob', 'dave'])):  # fmt: skip
        name, _ = lab.make_file(sender, label, 200)
        lab.command(sender, f'fd-media mandatory completed {target} /tmp/{name}')
        lab.wait(f'{label} {sender} sends a file over the media plane to {" ".join(recipients)}', lambda: all(any(
            entry.get('name') == name and entry.get('state') == 'received' and entry.get('hash_verified')
            for entry in lab.data(user, 'media_files') or []) for user in recipients), 40)
        message = next(entry['message_id'] for entry in lab.data(recipients[0], 'media_files') if entry.get('name') == name)
        lab.wait(f'{label} completed: the notifications reach {sender}', lambda: all(
            COMPLETED in lab.file_notices(sender, message, user) for user in recipients), 30)
        lab.wait(f'{label} the session ends', lambda: not lab.data(sender, 'media_session') and (
            lab.data(sender, 'media_result') or {}).get('state') == 'delivered', 40)


# ------------------------------------------------------------------------------
def ip_connectivity(lab):
    """An IP tunnel between users of the two systems (TS 24.282 clause 20, TS 24.582 clause 13)."""
    addresses = {}
    for user in ('alice', 'bob'):
        system, role = USERS[user]
        config = json.loads((lab.directory / system / f'generated/{role}.json').read_text())
        addresses[user] = config['mcdata']['ipconn']['address']

    def state(user):
        return (lab.data(user, 'ipconn') or {}).get('state')

    for label, caller, called in (('IDF-13', 'alice', 'bob'), ('IDF-14', 'bob', 'alice')):
        lab.command(caller, f'ipcon {lab.ids[called]}')
        lab.wait(f'{label} {caller} opens a tunnel with {called}', lambda: state(caller) == state(called) == 'open')
        for source, target in ((caller, called), (called, caller)):
            lab.command(source, f'ipcon-ping {addresses[target]} 5 1200')
            lab.wait(f'{label} IP traffic from {source}, answered by {target}', lambda: sum(
                entry['from'] == addresses[target] for entry in lab.data(source, 'ipconn_pings') or []) >= 5)
        lab.command(called, 'ipcon close')
        lab.wait(f'{label} {called} ends it', lambda: 'open' not in (state(caller), state(called)))


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    one_to_one(lab)
    refusals(lab)
    group(lab, 'IDF-07', 'sip:shared@b.test', 'alice', 'carol', 'bob', 'b')
    group(lab, 'IDF-08', 'sip:shared@a.test', 'alice', 'carol', 'dave', 'a')
    media_plane(lab)
    ip_connectivity(lab)


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-files', __doc__).run(body)
