#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCData ad hoc groups with users of two interconnected systems (tools/interconnect-lab.py prepare ... --mcdata):
participants by list and by criteria, changes of a session's participants and emergency alerts.

Specifications: TS 24.282 V19.7.0 (Rel-19) clauses 16.2A, 24.3.5, 24.3.6, 24.4.2, 24.4.4, 24.4.5 and 24.4.6.
"""

from interconnect_lab import InterconnectDataLab, USERS

A, B = 'sip:shared@a.test', 'sip:shared@b.test'


# ------------------------------------------------------------------------------
def members(lab, *users):
    """The identities of users, as a command lists them."""
    return ','.join(lab.ids[user] for user in users)


# ------------------------------------------------------------------------------
def on(lab, label, group, *users):
    """Of the four members, these are affiliated to the group, and nobody else."""
    for user in ('alice', 'carol', 'bob', 'dave'):
        lab.command(user, f'mcdata-{"affiliate" if user in users else "deaffiliate"} {group}')
    lab.wait(f'{label} affiliated to {group}: {", ".join(users) or "nobody"}', lambda: all(
        (group in (lab.data(user, 'affiliations') or [])) is (user in users)
        for user in ('alice', 'carol', 'bob', 'dave')), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def message(lab, label, sender, target, receivers):
    """An SDS to an ad hoc group reaches these users, and nobody else; the ad hoc group's identity."""
    text = lab.unique(label)
    lab.send(f'{label} {sender} to {target}: 202', sender, f'sds-adhoc {target} {text}')

    def got(user):
        return [entry['group'] for entry in lab.inbox(user, text) if entry['from'] == lab.ids[sender]]

    lab.wait(f'{label} {", ".join(receivers)} have it', lambda: all(got(user) for user in receivers))
    lab.check(f'{label} nobody else has it', not any(got(user) for user in lab.users if user not in receivers))
    return got(receivers[0])[0]


# ------------------------------------------------------------------------------
def joined(lab, users):
    """These users are in a session, and nobody else."""
    return all(bool(lab.data(user, 'media_session')) is (user in users) for user in lab.users)


# ------------------------------------------------------------------------------
def says(lab, label, sender, users):
    """A message in the session reaches its other participants."""
    text = lab.unique(label)
    lab.command(sender, f'sds-session send {text}')
    lab.wait(f'{label} {sender} is read by the others in the session',
             lambda: all(lab.media_received(user, text) for user in users if user != sender))  # fmt: skip


# ------------------------------------------------------------------------------
def closed(lab, label, first):
    """The initiator, then whoever is left, leaves the session."""
    lab.command(first, 'sds-session close')
    for user in lab.users:
        if user != first and lab.data(user, 'media_session'):
            lab.command(user, 'sds-session close')
    lab.wait(f'{label} the session ends', lambda: joined(lab, ()), 30)


# ------------------------------------------------------------------------------
def by_list(lab, label, first, partner, colleague, other):
    """Participants of both systems: messages, a file and a session, whose participants the partner's user changes."""
    group = message(lab, label, first, members(lab, partner, colleague), [partner, colleague])
    lab.check(f'{label} controlled by the system of {first}', group.endswith(f'@{USERS[first][0]}.test'))
    message(lab, f'{label} again:', partner, f'group={group}', [first, colleague])
    name, _ = lab.make_file(first, label, 300)
    lab.command(first, f'fd-media mandatory adhoc={members(lab, partner, colleague)} /tmp/{name}')
    lab.wait(f'{label} a file reaches {partner} and {colleague}', lambda: all(
        any(entry.get('name') == name for entry in lab.data(user, 'media_files') or [])
        for user in (partner, colleague)), 30)  # fmt: skip
    lab.wait(f'{label} the file\'s session ends', lambda: joined(lab, ()), 30)

    lab.command(first, f'sds-session adhoc={members(lab, partner, colleague)}')
    lab.wait(f'{label} a session of the three', lambda: joined(lab, (first, partner, colleague)), 30)
    for user in (first, partner, colleague):
        says(lab, label, user, (first, partner, colleague))
    lab.command(partner, f'sds-session modify add={lab.ids[other]} remove={lab.ids[colleague]}')
    lab.wait(f'{label} {partner} adds {other} and removes {colleague}', lambda: joined(lab, (first, partner, other)), 30)
    says(lab, label, other, (first, partner, other))
    lab.command(partner, 'sds-session close')
    lab.wait(f'{label} {partner} leaves', lambda: joined(lab, (first, other)))
    lab.command(partner, 'sds-session rejoin')
    lab.wait(f'{label} {partner} returns by the session identity', lambda: joined(lab, (first, partner, other)))
    says(lab, label, partner, (first, partner, other))
    lab.command(partner, 'sds-session close')
    lab.wait(f'{label} {partner} leaves again', lambda: joined(lab, (first, other)))
    lab.command(partner, 'mcdata-pre-establish')
    lab.wait(f'{label} {partner} has a pre-established session with its own system',
             lambda: (lab.data(partner, 'pre_session') or {}).get('state') == 'established')  # fmt: skip
    lab.command(partner, 'sds-session rejoin')
    lab.wait(f'{label} {partner} returns over it', lambda: joined(lab, (first, partner, other)))
    says(lab, label, partner, (first, partner, other))
    closed(lab, label, first)
    lab.command(partner, 'mcdata-pre-release')


# ------------------------------------------------------------------------------
def by_criteria(lab, label, first, group, partner, other):
    """Criteria naming a group of the other system, which names its users (24.4.6.1), follows them during a session
    (24.3.5.2.1) and is told of its end (24.4.6.2)."""
    system = USERS[partner][0]
    on(lab, label, group, partner)
    message(lab, label, first, f'criteria=affiliated:{group}', [partner])
    lab.wait(f'{label} system {system} is told when it is over', lambda: not lab.role_status(
        system, 'mcdata-server').get('criteria_watches'), 30)  # fmt: skip
    lab.command(first, f'sds-session adhoc=criteria=affiliated:{group}')
    lab.wait(f'{label} a session with {partner}', lambda: joined(lab, (first, partner)), 30)
    says(lab, label, partner, (first, partner))
    on(lab, label, group, partner, other)
    lab.wait(f'{label} {other}, affiliated during the session, is invited', lambda: joined(lab, (first, partner, other)), 30)
    says(lab, label, other, (first, partner, other))
    on(lab, label, group, partner)
    lab.wait(f'{label} {other}, no longer affiliated, is removed', lambda: joined(lab, (first, partner)), 30)
    lab.command(first, f'sds-session modify criteria=member:{group}')
    everyone = ('alice', 'carol', 'bob', 'dave')
    lab.wait(f'{label} new criteria: the members of {group}', lambda: joined(lab, everyone), 30)
    says(lab, label, other, everyone)
    closed(lab, label, first)
    lab.wait(f'{label} system {system} stops determining its users', lambda: not lab.role_status(
        system, 'mcdata-server').get('criteria_watches'), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def alert(lab, label, first, group, partner, other):
    """An ad hoc group emergency alert for users of the other system: it follows who meets the criteria, a message goes to
    its ad hoc group, and the partner's user cancels it."""

    def latest(user):
        entries = [entry for entry in lab.data(user, 'adhoc_alerts') or [] if entry['from'] == lab.ids[first]]
        return entries[-1] if entries else {}

    on(lab, label, group, partner)
    lab.command(first, f'mcdata-adhoc-alert on criteria=affiliated:{group} {label}')
    lab.wait(f'{label} alert of {first} confirmed', lambda: lab.data(first, 'adhoc_alert_state') == 3
             and lab.data(first, 'adhoc_alert').get('group'))  # fmt: skip
    raised = lab.data(first, 'adhoc_alert')['group']
    lab.wait(f'{label} {partner} is alerted', lambda: latest(partner).get('group') == raised and latest(partner)['alert'])
    lab.check(f'{label} {other} is not', latest(other).get('group') != raised)
    on(lab, label, group, partner, other)
    lab.wait(f'{label} {other}, affiliated meanwhile, is alerted',
             lambda: latest(other).get('group') == raised and latest(other)['alert'])  # fmt: skip
    lab.command(partner, f'mcdata-adhoc-alert off originated-by={lab.ids[first]}')
    lab.wait(f'{label} {partner} cancels it: {first} and {other} are told',
             lambda: latest(other).get('alert') is False and lab.data(first, 'adhoc_alert_state') == 1)  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for group in (A, B):
        on(lab, 'IDH-01', group)
    by_list(lab, 'IDH-01', 'alice', 'bob', 'carol', 'dave')
    by_list(lab, 'IDH-02', 'bob', 'alice', 'dave', 'carol')
    by_criteria(lab, 'IDH-03', 'alice', B, 'bob', 'dave')
    by_criteria(lab, 'IDH-04', 'bob', A, 'alice', 'carol')
    label = 'IDH-05 system b does not name the users of a group of its own only'
    target = 'criteria=affiliated:sip:operations@b.test'
    if lab.lab['protected']:  # the client asks for the ad hoc group and its key first
        lab.command('alice', f'sds-adhoc {target} no')
        lab.wait(label, lambda: lab.logged('alice', 'client_error', reason='ad hoc group determination: 403'))
    else:
        lab.send(label, 'alice', f'sds-adhoc {target} no', 403, '240')
    lab.check('IDH-05 the refusal is system b\'s', lab.logged_by('b', 'mcdata_adhoc_criteria_refused'))
    alert(lab, 'IDH-06', 'alice', B, 'bob', 'dave')
    alert(lab, 'IDH-07', 'bob', A, 'alice', 'carol')


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-adhoc', __doc__).run(body)
