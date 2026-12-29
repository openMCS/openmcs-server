#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCData groups across two interconnected systems (tools/interconnect-lab.py prepare ... --mcdata
--mcdata-pre-established).

The group sip:shared of each system has two members of each. The system of the group's domain controls its communications
(TS 24.282 clauses 9.2.2.4, 9.2.3.4 and 9.2.4.4); the other one passes the requests of its members on, after checking what
their own profiles allow, and keeps their copies in its own message store (clause 21.3.1). In a protected lab the payloads
are protected by the group key that each GMS gives its own members (TS 33.180 clause 11.1.2.2).

Specifications: TS 24.282 V19.7.0, TS 24.582 V19.0.0, TS 24.481 V19.3.0, TS 33.180 V19.4.0 (Rel-19).
"""

import json
from pathlib import Path
import subprocess
import time

from interconnect_lab import USERS, InterconnectDataLab

HERE = Path(__file__).resolve().parent
MEMBERS = ('alice', 'carol', 'bob', 'dave')
DELIVERED = 2


# ------------------------------------------------------------------------------
def others(*users):
    """The members but these."""
    return [user for user in MEMBERS if user not in users]


# ------------------------------------------------------------------------------
def affiliate(lab, label, group, users=MEMBERS):
    """The users are affiliated to the group."""
    for user in users:
        lab.command(user, f'mcdata-affiliate {group}')
    lab.wait(f'{label} members of both systems affiliated to {group}',
             lambda: all(group in (lab.data(user, 'affiliations') or []) for user in users), 30)  # fmt: skip
    if lab.lab['protected']:
        lab.wait(f'{label} and have the key of {group} from their own GMS', lambda: all(
            lab.logged(user, 'group_key_installed', group_id=group) for user in users), 30)


# ------------------------------------------------------------------------------
def received(lab, users, text, sender, plane='inbox'):
    """Every one of the users has the text from the sender."""
    have = lab.inbox if plane == 'inbox' else lab.media_received
    return all(any(entry['from'] == lab.ids[sender] for entry in have(user, text)) for user in users)


# ------------------------------------------------------------------------------
def no_session(lab):
    """No member has a session."""
    return not any(lab.data(user, 'media_session') for user in MEMBERS)


# ------------------------------------------------------------------------------
def enable_store(lab):
    """The members ask their own systems to keep copies of their communications (TS 24.282 clause 21.3.2.2)."""
    for user in MEMBERS:
        lab.command(user, 'mcdata-msgstore-ctrl enable all-private all-group')
        lab.wait(f'IDG-01 {user} has its communications stored in its own system',
                 lambda user=user: ((lab.status(user).get('msgstore') or {}).get('control') or {}).get('status') == 200)


# ------------------------------------------------------------------------------
def stored(lab, user, group, message):
    """The user finds the message of the group in its own system's store."""
    objects = (lab.status(user).get('msgstore') or {}).get('objects', {})
    if any(message in json.dumps(entry) and group in json.dumps(entry) for entry in objects.values()):
        return True
    lab.command(user, 'mcdata-msgstore sync')
    return False


# ------------------------------------------------------------------------------
def signalling_plane(lab, label, group, sender, partner):
    """A message of a member of each system, notified, and found by every member in its own store."""
    for user in (sender, partner):
        text = lab.unique(label)
        message = lab.send(f'{label} {user} to {group}: 202', user, f'sds-group delivery {group} {text}')
        lab.wait(f'{label} the other members have it from {user}', lambda: received(lab, others(user), text, user))
        lab.wait(f'{label} delivered: the notifications of both systems reach {user}', lambda: all(
            DELIVERED in lab.notified(user, message, other) for other in others(user)))
        lab.wait(f'{label} every member finds it in the store of its own system',
                 lambda: all(stored(lab, member, group, message) for member in MEMBERS), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def refusals(lab):
    """What the sender's own profile or its service's limits do not allow, and what the group's system refuses."""
    lab.send('IDG-04 more than the signalling plane takes: 403 with warning 203 of the own system', 'carol',
             'sds-group sip:shared@b.test ' + 'x' * 1200, 403, '203')  # fmt: skip
    if lab.lab['protected']:  # its client has no key of the group and sends nothing
        lab.command('erin', 'sds-group sip:shared@b.test refused')
        lab.wait('IDG-04 a user who is no member has no key of the group',
                 lambda: 'no active group key' in (lab.status('erin').get('last_error') or ''))  # fmt: skip
    else:
        lab.send('IDG-04 a user who is no member: refused by the system of the group', 'erin',
                 'sds-group sip:shared@b.test refused', 403)  # fmt: skip
        lab.send('IDG-04 a group the partner system does not know: 404', 'alice', 'sds-group sip:nobody@b.test lost',
                 404)  # fmt: skip


# ------------------------------------------------------------------------------
def media_plane(lab, label, group, sender):
    """A message over the media plane and a session joined from both systems, with its participants."""
    text = lab.unique(label)
    lab.send_media(f'{label} {sender} to {group} over the media plane', sender, f'group={group}', text)
    lab.wait(f'{label} the other members have it', lambda: received(lab, others(sender), text, sender, 'media'), 30)
    lab.wait(f'{label} the legs end', lambda: no_session(lab))

    lab.command(sender, f'sds-session group={group}')
    lab.wait(f'{label} a session with members of both systems',
             lambda: all(lab.data(user, 'media_session') for user in MEMBERS), 30)  # fmt: skip
    for user in MEMBERS:
        text = lab.unique(label)
        lab.command(user, f'sds-session send {text}')
        lab.wait(f'{label} a message of {user} in the session',
                 lambda user=user, text=text: received(lab, others(user), text, user, 'media'))  # fmt: skip
    for user in {'alice', 'bob'}.difference(lab.no_conference):
        lab.command(user, 'sds-session conference')
        lab.wait(f'{label} {user} sees the participants of both systems', lambda user=user: {
            entry['id'] for entry in (lab.data(user, 'conference') or {}).get('participants', [])} == {
                lab.ids[member] for member in MEMBERS})
        lab.command(user, 'sds-session conference end')
    left = others(sender)[0]
    lab.command(left, 'sds-session close')
    lab.wait(f'{label} {left} leaves, the session goes on', lambda: not lab.data(left, 'media_session')
             and all(lab.data(user, 'media_session') for user in others(left)))  # fmt: skip
    lab.command(sender, 'sds-session close')
    for user in others(sender, left):
        if lab.data(user, 'media_session'):
            lab.command(user, 'sds-session close')
    lab.wait(f'{label} released', lambda: no_session(lab), 30)


# ------------------------------------------------------------------------------
def status_and_data(lab, label, group, sender):
    """The enhanced status of the group (TS 24.282 clause 14) and its dynamic data (clause 8.2.7)."""
    before = {user: len(lab.inbox(user)) for user in MEMBERS}
    lab.command(sender, f'sds-status {group} 1')
    lab.wait(f'{label} the status of {sender} reaches the members of both systems', lambda: all(
        len(lab.inbox(user)) > before[user] and lab.inbox(user)[-1]['from'] == lab.ids[sender]
        for user in others(sender)))

    def dynamic():
        return (lab.status(sender).get('mcdata_group_dynamic_data') or {}).get(group) or {}

    lab.command(sender, f'mcdata-gdd-subscribe {group}')
    lab.wait(f'{label} {sender} sees who is affiliated to {group} in both systems', lambda: all(
        lab.ids[user] in json.dumps(dynamic()) for user in MEMBERS))
    lab.command('dave', f'mcdata-deaffiliate {group}')
    lab.wait(f'{label} and that dave leaves it', lambda: lab.ids['dave'] not in json.dumps(dynamic()), 30)
    affiliate(lab, label, group, ('dave',))
    lab.command(sender, f'mcdata-gdd-unsubscribe {group}')


# ------------------------------------------------------------------------------
def priority(lab, label, group, sender, unauthorised):
    """Emergency and imminent peril communications and an emergency alert (TS 24.282 clauses 6.3.7 and 16)."""
    for kind, state in (('emergency', 'MDEG 2'), ('imminent', 'MDIG 2')):
        lab.command(sender, f'sds-session group={group} {kind}')
        lab.wait(f'{label} {kind} communication of {sender}: every member is told', lambda: all(
            lab.data(user, 'media_session') and lab.data(user, f'group_{kind}_state', '').startswith(state)
            for user in MEMBERS), 30)
        text = lab.unique(label)
        lab.command(sender, f'sds-session send {text}')
        lab.wait(f'{label} a message in it', lambda: received(lab, others(sender), text, sender, 'media'))
        lab.command(sender, f'sds-session {kind} cancel')
        lab.wait(f'{label} the {kind} is cancelled at every member', lambda: not any(
            lab.data(user, f'group_{kind}_state', '').startswith(state) for user in MEMBERS))
        for user in (sender, *others(sender)):
            if lab.data(user, 'media_session'):
                lab.command(user, 'sds-session close')
        lab.wait(f'{label} released', lambda: no_session(lab), 30)

    lab.command(unauthorised, f'sds-session group={group} emergency')
    lab.wait(f'{label} {unauthorised} may not: 403 with warning 233 of its own system', lambda: (
        (lab.data(unauthorised, 'media_result') or {}).get('status') == 403
        and '233' in lab.data(unauthorised, 'media_result').get('warning', '')))

    def alerted(user):
        return lab.ids[sender] in ((lab.data(user, 'alerts_received') or {}).get(group) or {})

    lab.command(sender, f'mcdata-alert group={group}')
    lab.wait(f'{label} an alert of {sender} reaches the members of both systems',
             lambda: all(alerted(user) for user in others(sender))
             and lab.data(sender, 'alert_state', '').startswith('MDEA 3'))  # fmt: skip
    lab.command(sender, f'mcdata-alert cancel group={group}')
    lab.wait(f'{label} and its cancellation', lambda: not any(alerted(user) for user in others(sender))
             and lab.data(sender, 'alert_state', '').startswith('MDEA 1'))  # fmt: skip


# ------------------------------------------------------------------------------
def pre_established(lab, label, group, sender):
    """A session of a partner's group over the sender's pre-established session (TS 24.282 clause 9.2.5)."""
    lab.command(sender, 'mcdata-pre-establish')
    lab.wait(f'{label} {sender} has a pre-established session with its own system',
             lambda: (lab.data(sender, 'pre_session') or {}).get('state') == 'established')  # fmt: skip
    lab.command(sender, f'sds-session group={group}')
    lab.wait(f'{label} a session of {group} over it', lambda: all(
        lab.data(user, 'media_session') for user in MEMBERS), 30)
    for user in (sender, others(sender)[-1]):
        text = lab.unique(label)
        lab.command(user, f'sds-session send {text}')
        lab.wait(f'{label} a message of {user} in it',
                 lambda user=user, text=text: received(lab, others(user), text, user, 'media'))  # fmt: skip
    for user in (sender, *others(sender)):
        if lab.data(user, 'media_session'):
            lab.command(user, 'sds-session close')
    lab.wait(f'{label} released', lambda: no_session(lab), 30)
    lab.command(sender, 'mcdata-pre-release')


# ------------------------------------------------------------------------------
def members_change(lab):
    """A member of the partner system leaves the group at its home GMS: it gets no more messages, the others a new key."""
    path = lab.directory / 'a/generated/site.json'

    def members(users):
        site = json.loads(path.read_text())
        group = next(group for group in site['groups'] if group['id'] == 'sip:shared@a.test')
        group['mcdata']['members'] = [lab.ids[user] for user in users]
        path.write_text(json.dumps(site, indent=2) + '\n')
        subprocess.run(lab.compose('a') + ['restart', 'gms'], check=True, capture_output=True)

    members(('alice', 'carol', 'bob'))

    def reaches(users):
        text = lab.unique('IDG-12')
        lab.command('bob', f'sds-group sip:shared@a.test {text}')
        time.sleep(2)
        return received(lab, users, text, 'bob') and not any(lab.inbox(user, text) for user in others('bob', *users))

    lab.wait('IDG-12 dave taken out of the group at its home system: the others go on without', lambda: reaches(
        ('alice', 'carol')), 60)
    # System a refuses him as no member (TS 24.282 clause 8.3.3.3 step 5), so he is out of the group.
    lab.command('dave', 'mcdata-deaffiliate sip:shared@a.test')
    lab.wait('IDG-12 dave can give up his affiliation, no member any more',
             lambda: 'sip:shared@a.test' not in (lab.data('dave', 'affiliations') or []))  # fmt: skip
    members(MEMBERS)

    def joins():
        lab.command('dave', 'mcdata-affiliate sip:shared@a.test')
        time.sleep(2)
        return 'sip:shared@a.test' in (lab.data('dave', 'affiliations') or [])

    # System a's server refuses him until it has the new document from its GMS, some seconds after the restart.
    lab.wait('IDG-12 dave a member again, whom system a lets in', joins, 60)
    affiliate(lab, 'IDG-12 dave a member again:', 'sip:shared@a.test', ('dave',))
    lab.wait('IDG-12 and hears the group again', lambda: reaches(('alice', 'carol', 'dave')), 60)


# ------------------------------------------------------------------------------
def affiliations_of_another(lab):
    """TS 24.282 clauses 8.3.2.3, 8.3.2.4 and 8.3.2.8 to 8.3.2.10: the affiliations of a partner's user seen and changed."""
    bob, group = lab.ids['bob'], 'sip:shared@b.test'
    seen = lambda: ((lab.data('alice', 'target_affiliations') or {}).get(bob) or {}).get('groups') or []  # noqa: E731
    joined = lambda: group in (lab.data('bob', 'affiliations') or [])  # noqa: E731
    lab.command('alice', f'mcdata-affiliation-subscribe {bob}')
    lab.wait('IDG-13 alice sees the affiliations of bob', lambda: group in seen())
    lab.command('bob', f'mcdata-deaffiliate {group}')
    lab.wait('IDG-13 and that bob leaves the group', lambda: not joined() and seen() and group not in seen())
    lab.command('alice', f'mcdata-affiliate-remote {bob} {group} affiliate mandatory')
    lab.wait('IDG-14 alice affiliates bob, and sees it', lambda: joined() and group in seen())
    lab.command('alice', f'mcdata-affiliate-remote {bob} {group} deaffiliate mandatory')
    lab.wait('IDG-14 and de-affiliates bob', lambda: not joined() and group not in seen())
    lab.command('alice', f'mcdata-affiliate-remote {bob} {group} affiliate negotiated')
    lab.wait('IDG-14 alice asks bob to affiliate',
             lambda: group in ((lab.data('bob', 'affiliation_command') or {}).get('affiliate') or []))  # fmt: skip
    lab.check('IDG-14 bob is not affiliated yet', not joined())
    lab.command('bob', 'mcdata-affiliation-accept')
    lab.wait('IDG-14 bob accepts, and alice sees it', lambda: joined() and group in seen())
    lab.command('alice', f'mcdata-affiliation-unsubscribe {bob}')
    refused_to_erin(lab, bob, group)


# ------------------------------------------------------------------------------
def refused_to_erin(lab, bob, group):
    """erin has none of these rights: her own system refuses each request."""
    lab.command('erin', f'mcdata-affiliation-subscribe {bob}')
    lab.wait('IDG-15 erin may not see them: 403',
             lambda: lab.logged('erin', 'mcdata_target_affiliation_subscription', target=bob, status=403))  # fmt: skip
    lab.command('erin', f'mcdata-affiliate-remote {bob} {group} affiliate negotiated')
    lab.wait('IDG-15 nor ask bob to affiliate: 403',
             lambda: lab.logged('erin', 'mcdata_affiliation_request_delivered', target=bob, status=403))  # fmt: skip
    # The client changes only the affiliations it has seen: the request comes from the probe (affiliation_other_scenario.py).
    system, role = USERS['erin']
    for name in ('affiliation_probe.py', 'affiliation_other_probe.py', 'sip_negative.py'):
        subprocess.run([*lab.compose(system), 'cp', str(HERE / name), f'{role}:/tmp/{name}'], check=True, capture_output=True)
    run = subprocess.run(
        [*lab.compose(system), 'exec', '-T', role, 'python3', '/tmp/affiliation_other_probe.py', '--config', f'/config/{role}.json',
         '--service', 'mcdata', '--target', bob, '--target-client', 'unknown', '--groups', group,
         *([] if lab.lab['tls'] else ['--disable-tls'])],
        capture_output=True, text=True, timeout=60, check=True)  # fmt: skip
    lab.check('IDG-15 nor affiliate bob: 403', json.loads(run.stdout.strip().splitlines()[-1])[0] == 403)
    asked = dict(user_id=lab.ids['erin'], target=bob)
    lab.check('IDG-15 and system a asks nothing of the partner', not any(
        lab.logged_by('a', event, **asked)
        for event in ('mcdata_affiliation_subscription_relayed', 'mcdata_affiliation_change_relayed')))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for group in ('sip:shared@a.test', 'sip:shared@b.test'):
        affiliate(lab, 'IDG-01', group)
    enable_store(lab)
    signalling_plane(lab, 'IDG-02', 'sip:shared@a.test', 'alice', 'bob')
    signalling_plane(lab, 'IDG-03', 'sip:shared@b.test', 'bob', 'alice')
    refusals(lab)
    media_plane(lab, 'IDG-05', 'sip:shared@b.test', 'alice')
    media_plane(lab, 'IDG-06', 'sip:shared@a.test', 'carol')
    status_and_data(lab, 'IDG-07', 'sip:shared@b.test', 'alice')
    status_and_data(lab, 'IDG-08', 'sip:shared@a.test', 'bob')
    priority(lab, 'IDG-09', 'sip:shared@b.test', 'alice', 'carol')
    priority(lab, 'IDG-10', 'sip:shared@a.test', 'bob', 'dave')
    pre_established(lab, 'IDG-11', 'sip:shared@b.test', 'alice')
    if lab.follows_others:
        affiliations_of_another(lab)
    members_change(lab)


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-group', __doc__).run(body)
