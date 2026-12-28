#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""One-to-one MCData between two interconnected systems (tools/interconnect-lab.py prepare ... --mcdata): messages over
the signalling and the media plane, SDS sessions disposition notifications and refused partners.

The sender's system controls the communication; the recipient's is its terminating participating function, which applies
the recipient's profile (TS 24.282 clauses 9.2.2.3.2, 9.2.3.3.4 and 9.2.4.3.4). In a protected lab the payloads are
end-to-end protected by a PCK made for the recipient's KMS, which the sender's server names in a KMS Redirect Response
(TS 33.180 clause 5.2.8.2.3).

Specifications: TS 24.282 V19.7.0, TS 24.582 V19.0.0, TS 33.180 V19.4.0, TS 23.280 V19.10.1 (Rel-19).
"""

from interconnect_lab import InterconnectDataLab
from interconnect_private_scenario import raw_message

DELIVERED, READ = 2, 3


# ------------------------------------------------------------------------------
def redirected(lab, label, sender, recipient):
    """In a protected lab: the sender was told the KMS of the partner's user, and the message went under its key."""
    if not lab.lab['protected']:
        return
    told = lab.data(sender, 'last_krr') or {}
    lab.check(f'{label} the PCK is made for the KMS of the partner system, named in a KMS Redirect Response',
              told.get('target') == lab.ids[recipient] and told.get('result') == 'new MIKEY message')  # fmt: skip


# ------------------------------------------------------------------------------
def signalling_plane(lab):
    """Messages over the signalling plane in both directions, with their notifications."""
    for label, sender, recipient in (('IDP-01', 'alice', 'bob'), ('IDP-02', 'bob', 'alice')):
        text = lab.unique(label)
        message = lab.send(f'{label} {sender} to {recipient}: 202', sender, f'sds both {lab.ids[recipient]} {text}')
        lab.wait(f'{label} {recipient} has it from {sender}', lambda: any(
            entry['from'] == lab.ids[sender] and entry['message_id'] == message for entry in lab.inbox(recipient, text)))
        lab.wait(f'{label} delivered: the notification crosses back',
                 lambda: DELIVERED in lab.notified(sender, message, recipient))  # fmt: skip
        lab.command(recipient, f'sds-display {message}')
        lab.wait(f'{label} read', lambda: READ in lab.notified(sender, message, recipient))
        if label == 'IDP-01':  # the recipient answers under the same key
            redirected(lab, label, sender, recipient)

    reply = lab.unique('IDP-03')
    message = lab.inbox('bob')[-1]['message_id']
    lab.command('bob', f'sds-reply {message} {reply}')
    lab.wait('IDP-03 a reply in the same conversation', lambda: any(
        entry.get('conversation_id') == lab.inbox('bob')[-1]['conversation_id'] for entry in lab.inbox('alice', reply)))


# ------------------------------------------------------------------------------
def refusals(lab):
    """The answers of the partner system reach the sender."""
    lab.send('IDP-04 a user who does not accept the sender: 403 with warning 230 of the partner system', 'erin',
             f'sds {lab.ids["dave"]} refused', 403, '230')  # fmt: skip
    lab.send('IDP-05 a user the partner system does not know: 404', 'carol', 'sds sip:nobody.mcdata@b.test lost', 404)
    lab.send('IDP-05 a user of a system that is no partner: 404', 'carol', 'sds sip:nobody.mcdata@c.test lost', 404)
    lab.send('IDP-06 a user who may not send is refused by its own system: 403 with warning 200', 'grace',
             f'sds {lab.ids["bob"]} refused', 403, '200')  # fmt: skip
    lab.send_media('IDP-07 over the media plane likewise: 403 with warning 230', 'erin', lab.ids['dave'], 'refused',
                   403, '230')  # fmt: skip
    lab.send_media('IDP-07 an unknown user: 404', 'carol', 'sip:nobody.mcdata@b.test', 'lost', 404)


# ------------------------------------------------------------------------------
def media_plane(lab):
    """Messages over the media plane, both ways, and an SDS session."""
    for label, sender, recipient in (('IDP-08', 'carol', 'dave'), ('IDP-09', 'dave', 'carol')):
        text = lab.unique(label)
        lab.send_media(f'{label} {sender} to {recipient} over the media plane', sender, lab.ids[recipient], text)
        lab.wait(f'{label} {recipient} has it from {sender}', lambda: any(
            entry['from'] == lab.ids[sender] for entry in lab.media_received(recipient, text)))
        lab.wait(f'{label} the session ends', lambda: (lab.data(sender, 'media_result') or {}).get('state') == 'delivered')
        if label == 'IDP-08':
            redirected(lab, label, sender, recipient)

    lab.command('alice', f'sds-session {lab.ids["bob"]}')
    lab.wait('IDP-10 an SDS session with a user of the partner system', lambda: all(
        lab.data(user, 'media_session') for user in ('alice', 'bob')))
    first, second = lab.unique('IDP-10a'), lab.unique('IDP-10b')
    lab.command('alice', f'sds-session send delivery {first}')
    lab.wait('IDP-10 a message of the inviting user', lambda: lab.media_received('bob', first))
    lab.wait('IDP-10 its notification in the session', lambda: any(
        entry['type'] == DELIVERED for entry in lab.data('alice', 'media_notifications') or []))
    lab.command('bob', f'sds-session send {second}')
    lab.wait('IDP-10 a message of the invited user', lambda: lab.media_received('alice', second))
    lab.command('bob', 'sds-session close')
    lab.wait('IDP-10 the invited user ends it', lambda: not any(
        lab.data(user, 'media_session') for user in ('alice', 'bob')))


# ------------------------------------------------------------------------------
def forged(lab):
    """A partner is known by its server's certificate and speaks for its own users only (TS 33.180 clause 9.2)."""
    if not lab.lab['tls']:
        print('IDP-11 not run: SIP without TLS (--debug-sip)', flush=True)
        return
    psi, alice, bob = lab.edge['uri'] + 'a.test', lab.ids['alice'], lab.ids['bob']
    for label, source, asserted, calling in (
            ('a partner naming a user of another domain', 'server', psi, 'sip:mallory.mcdata@b.test'),
            ('a partner asserting another PSI', 'server', lab.edge['uri'] + 'b.test', alice),
            ('a source that is no partner', 'interconnect', psi, alice)):  # fmt: skip
        status = raw_message(lab, source, asserted, calling, bob)
        lab.check(f'IDP-11 {label} is refused ({status})', status == 403)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    signalling_plane(lab)
    refusals(lab)
    media_plane(lab)
    forged(lab)


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-private', __doc__).run(body)
