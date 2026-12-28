#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCVideo group calls across two interconnected systems (tools/interconnect-lab.py prepare ... --mcvideo --private-call;
the same with --protected and --priority).

The groups shared and shared-chat of each system have alice and carol (system a), bob and dave (system b) as MCVideo
members, shared-video all eight users. The system of the group's domain controls its calls (TS 24.281 clauses 9.2.1.4
and 9.2.2.4) and their transmission and reception control (TS 24.581 clauses 6.3.4 to 6.3.6); the other system's GMS
takes the group document, and in a protected lab the group key, from the home GMS (TS 23.280 clause 10.2.7.3, TS 33.180
clause 11.1.2.2).

Specifications: TS 24.281 V19.6.0, TS 24.581 V19.2.0, TS 23.280 V19.10.1, TS 33.180 V19.4.0 (Rel-19).
"""

import json
import subprocess
import time

from interconnect_lab import InterconnectVideoLab

MEMBERS = ('alice', 'carol', 'bob', 'dave')


# ------------------------------------------------------------------------------
def select(lab, label, group, users=MEMBERS):
    """The users select the group and are affiliated to it; in a protected lab they hold its key."""
    for user in users:
        lab.command(user, f'mcvideo-group {group} affiliate')
    lab.wait(f'{label} members of both systems affiliated to {group}',
             lambda: all(lab.video(user, 'selected_group') == group and group in lab.video(user, 'affiliations', [])
                         and (not lab.lab['protected'] or lab.video(user, 'group_key_id')) for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def in_call(lab, group, users):
    """One call of the group, controlled in the group's own system, active at the users and no others."""
    home = 'a' if group.endswith('@a.test') else 'b'
    sessions = lab.sessions(home)
    return (
        len(sessions) == 1
        and set(sessions[0].get('participants', [])) == {lab.ids[user] for user in users}
        and not lab.sessions('b' if home == 'a' else 'a')
        and all((lab.video(user, 'call_state', 'idle') == 'active') is (user in users) for user in lab.users)
    )


# ------------------------------------------------------------------------------
def rest(sender, users=MEMBERS):
    """The users but the sender."""
    return [user for user in users if user != sender]


# ------------------------------------------------------------------------------
def prearranged(lab, label, domain, caller, other):
    """A prearranged call, transmissions from both systems, the participants, leaving, joining again and release."""
    group = f'sip:shared@{domain}'
    select(lab, label, group)
    lab.command(caller, 'mcvideo-call')
    lab.wait(f'{label} {caller} calls the group: active in both systems', lambda: in_call(lab, group, MEMBERS))
    lab.wait(f'{label} every member sees the four participants', lambda: all(
        set(lab.video(user, 'participants') or {}) == {lab.ids[member] for member in MEMBERS} for user in MEMBERS))  # fmt: skip
    lab.pictures(label, caller, rest(caller))
    lab.pictures(label, other, rest(other))
    for user in ('carol', 'dave'):
        lab.command(user, 'mcvideo-hangup')
    lab.wait(f'{label} a member of each system leaves', lambda: in_call(lab, group, (caller, other)))
    for user in ('carol', 'dave'):
        lab.command(user, 'mcvideo-call')
    lab.wait(f'{label} both join again', lambda: in_call(lab, group, MEMBERS))
    lab.pictures(label, other, rest(other))
    lab.hang_up(label, 'carol', 'dave', other, caller)


# ------------------------------------------------------------------------------
def late_entry(lab, label, domain, caller):
    """A member of the partner system who affiliates during the call, and during a transmission, is brought in."""
    group = f'sip:shared@{domain}'
    select(lab, label, group)
    lab.command('dave', f'mcvideo-deaffiliate {group}')
    lab.wait(f'{label} dave not affiliated', lambda: group not in lab.video('dave', 'affiliations', []))
    lab.command(caller, 'mcvideo-call')
    lab.wait(f'{label} a call without dave', lambda: in_call(lab, group, ('alice', 'carol', 'bob')))
    lab.command(caller, 'mcvideo-transmit')
    lab.wait(f'{label} {caller} transmits', lambda: lab.video(caller, 'transmitting'))
    before = lab.video('dave', 'frames_received', 0)
    lab.command('dave', f'mcvideo-group {group} affiliate')
    lab.wait(f'{label} dave enters late', lambda: in_call(lab, group, MEMBERS), 30)
    if caller in lab.without_camera:
        lab.wait(f'{label} dave is told who transmits', lambda: lab.video('dave', 'transmitter') == lab.ids[caller])
    else:
        lab.wait(f'{label} dave sees the transmission', lambda: lab.video('dave', 'frames_received', 0) != before
                 and lab.equal_pictures(caller, 'dave') >= 5, 40)  # fmt: skip
    lab.command(caller, 'mcvideo-end')
    lab.pictures(label, 'dave', rest('dave'))
    lab.hang_up(label, 'carol', 'dave', 'bob', 'alice')


# ------------------------------------------------------------------------------
def chat(lab, label, domain):
    """A chat group call joined from both systems."""
    group = f'sip:shared-chat@{domain}'
    select(lab, label, group)
    joined = ('alice', 'bob', 'dave')
    for user in joined:
        lab.command(user, f'mcvideo-chat {group}')
    lab.wait(f'{label} joined from both systems', lambda: in_call(lab, group, joined))
    lab.pictures(label, 'alice', rest('alice', joined))
    lab.pictures(label, 'bob', rest('bob', joined))
    lab.hang_up(label, *joined)


# ------------------------------------------------------------------------------
def queue(lab, label, domain):
    """TS 24.581 clause 6.3.4: queued behind a transmitter of the other system, granted when that one ends, revoked
    after the time limit; a user whose client does not queue is rejected."""
    group, users = f'sip:shared-video@{domain}', tuple(lab.users)
    select(lab, label, group, users)
    lab.command('alice', 'mcvideo-call')
    lab.wait(f'{label} all eight users in the call', lambda: in_call(lab, group, users), 30)
    lab.command('alice', 'mcvideo-transmit')
    lab.wait(f'{label} alice transmits, shown in both systems', lambda: lab.video('alice', 'transmitting') and all(
        lab.video(user, 'transmitter') == lab.ids['alice'] for user in rest('alice', users)))  # fmt: skip
    lab.command('bob', 'mcvideo-transmit')
    lab.wait(f'{label} bob is queued', lambda: lab.video('bob', 'queue_position') == 1)
    lab.command('dave', 'mcvideo-transmit')
    lab.wait(f'{label} dave behind him', lambda: lab.video('dave', 'queue_position') == 2)
    lab.command('heidi', 'mcvideo-transmit')
    lab.wait(f'{label} heidi, not queueing, is rejected: cause 1', lambda: lab.video('heidi', 'reject_cause') == 1)
    lab.command('alice', 'mcvideo-end')
    lab.wait(f'{label} bob is granted from the queue', lambda: lab.video('bob', 'transmitting'))
    start = time.monotonic()
    lab.wait(f'{label} bob is revoked after the limit, dave granted',
             lambda: lab.video('bob', 'revocations', 0) and not lab.video('bob', 'transmitting')
             and lab.video('dave', 'transmitting'), 30)  # fmt: skip
    lab.check(f'{label} no sooner than the limit of 15 s', time.monotonic() - start >= 13)
    lab.command('dave', 'mcvideo-end')
    lab.wait(f'{label} dave ends', lambda: not lab.video('dave', 'transmitting'))


# ------------------------------------------------------------------------------
def reception(lab, label, sender, manual, other):
    """TS 24.581 clause 6.3.6, in the call of queue(): a user who has not accepted a transmission, or stopped receiving
    it, gets no video, although the controlling server is another system's."""
    users = rest(sender, [user for user in lab.users if user not in ('grace', 'heidi')])
    lab.pictures(label, sender, users, others=('grace', 'heidi'), end=False)
    lab.command(manual, 'mcvideo-receive')
    lab.wait(f'{label} {manual} accepts and sees the video', lambda: lab.video(manual, 'receiving')
             and lab.equal_pictures(sender, manual) >= 5, 30)  # fmt: skip
    lab.command(other, 'mcvideo-stop-receiving')
    lab.wait(f'{label} {other} stops receiving', lambda: lab.video(other, 'receiving') is False)
    time.sleep(0.5)
    before = lab.video(other, 'frames_received', 0)
    time.sleep(1.5)
    lab.check(f'{label} {other} gets no more video', lab.video(other, 'frames_received', 0) <= before + 1)
    lab.command(other, 'mcvideo-receive')
    lab.wait(f'{label} {other} receives again', lambda: lab.video(other, 'frames_received', 0) >= before + 10)
    lab.command(sender, 'mcvideo-end')
    lab.wait(f'{label} {sender} ends', lambda: not lab.video(sender, 'transmitting'))


# ------------------------------------------------------------------------------
def priority(lab, label, domain, caller, other):
    """An emergency and an imminent peril call, shown to the members of both systems; an emergency alert."""
    group = f'sip:shared@{domain}'
    select(lab, label, group)
    for kind in ('emergency', 'imminent'):
        lab.command(caller, f'mcvideo-call {kind}')
        lab.wait(f'{label} {kind} call of {caller}: every member is told', lambda value=kind: in_call(lab, group, MEMBERS)
                 and all(lab.video(user, 'priority') == value for user in MEMBERS))  # fmt: skip
        lab.pictures(f'{label} {kind}', other, rest(other))
        lab.command(caller, f'mcvideo-{kind} off')
        lab.wait(f'{label} {kind} cancelled at every member',
                 lambda: all(lab.video(user, 'priority') == 'normal' for user in MEMBERS))  # fmt: skip
        lab.hang_up(f'{label} {kind} call', 'carol', 'dave', other, caller)
    lab.command(caller, 'mcvideo-alert on')
    lab.wait(f'{label} emergency alert of {caller} shown to every other member',
             lambda: all(lab.ids[caller] in (lab.video(user, 'alerts') or {}) for user in rest(caller)))  # fmt: skip
    lab.command(caller, 'mcvideo-alert off')
    lab.wait(f'{label} alert cancelled',
             lambda: not any(lab.ids[caller] in (lab.video(user, 'alerts') or {}) for user in rest(caller)))  # fmt: skip


# ------------------------------------------------------------------------------
def shared_key(lab, users, group):
    """The GMK-ID that all the users hold for the group; None while they differ or one has none."""
    held = {(lab.video(user, 'group_keys') or {}).get(group) for user in users}
    return held.pop() or None if len(held) == 1 else None


# ------------------------------------------------------------------------------
def members_at_home(lab, members):
    """Change the MCVideo members of shared@a.test at its home GMS, which starts again with them."""
    path = lab.directory / 'a/generated/site.json'
    site = json.loads(path.read_text())
    group = next(group for group in site['groups'] if group['id'] == 'sip:shared@a.test')
    group['mcvideo']['members'] = [lab.ids[user] for user in members]
    path.write_text(json.dumps(site, indent=2) + '\n')
    subprocess.run(lab.compose('a') + ['restart', 'gms'], check=True, capture_output=True)


# ------------------------------------------------------------------------------
def rekey(lab, label):
    """A change of the MCVideo members at the home GMS gives those of both systems a new key, and the one who left none
    (TS 33.180 clauses 5.7.2 and 11.1.2.2)."""
    group, left = 'sip:shared@a.test', ('alice', 'carol', 'bob')
    select(lab, label, group)
    lab.wait(f'{label} the members of both systems hold the same group key', lambda: shared_key(lab, MEMBERS, group), 30)
    first = shared_key(lab, MEMBERS, group)
    try:
        members_at_home(lab, left)
        lab.wait(f'{label} dave removed: a new key in both systems',
                 lambda: shared_key(lab, left, group) not in (None, first), 60)  # fmt: skip
        lab.wait(f'{label} dave has deleted the group key and got no other',
                 lambda: group not in (lab.video('dave', 'group_keys') or {}))  # fmt: skip
        second = shared_key(lab, left, group)
        lab.command('alice', 'mcvideo-call')
        lab.wait(f'{label} a call without dave', lambda: in_call(lab, group, left), 30)
        lab.pictures(label, 'bob', rest('bob', left))
        lab.hang_up(label, *left)
    finally:
        members_at_home(lab, MEMBERS)

    def back():
        """dave selects the group again, refused the key until the GMS of dave's system has the member list."""
        if group not in (lab.video('dave', 'group_keys') or {}):
            lab.command('dave', f'mcvideo-group {group} affiliate')
            time.sleep(1)
        return shared_key(lab, MEMBERS, group) not in (None, first, second)

    lab.wait(f'{label} dave back: a third key in both systems', back, 60)


# ------------------------------------------------------------------------------
def affiliations(lab, label):
    """TS 24.281 clauses 8.2.2.2.8 to 8.2.2.2.10: the affiliations of a partner's user seen and changed."""
    bob, group = lab.ids['bob'], 'sip:shared@b.test'
    seen = lambda: (lab.video('alice', 'target_affiliations') or {}).get(bob, {})  # noqa: E731
    joined = lambda: group in lab.role_status('b', 'mcvideo-server').get('affiliations', {}).get(bob, [])  # noqa: E731
    lab.command('alice', f'mcvideo-affiliation-subscribe {bob}')
    lab.wait(f'{label} alice sees the affiliations of bob', lambda: bool(seen()))
    lab.command('alice', f'mcvideo-affiliate-remote {bob} {group} deaffiliate mandatory')
    lab.wait(f'{label} alice de-affiliates bob', lambda: not joined() and group not in str(seen()))
    lab.command('alice', f'mcvideo-affiliate-remote {bob} {group} affiliate mandatory')
    lab.wait(f'{label} alice affiliates bob and sees it', lambda: joined() and group in str(seen()))
    lab.command('alice', f'mcvideo-affiliate-remote {bob} {group} deaffiliate negotiated')
    lab.wait(f'{label} alice asks bob to de-affiliate', lambda: group in str(lab.video('bob', 'affiliation_command')))
    lab.check(f'{label} which bob has not done yet', joined())
    lab.command('bob', 'mcvideo-affiliation-accept')
    lab.wait(f'{label} bob accepts', lambda: not joined())
    lab.command('erin', f'mcvideo-affiliation-subscribe {bob}')
    lab.wait(f'{label} erin may not see them: 403',
             lambda: lab.logged('erin', 'mcvideo_target_affiliation_subscription', target=bob, status=403))  # fmt: skip


# ------------------------------------------------------------------------------
def selected_for(lab, label):
    """TS 24.281 clause 9.2.4: the group a partner's user has selected, changed; a group of either system."""
    for group in ('sip:shared@a.test', 'sip:shared@b.test'):
        lab.command('alice', f'mcvideo-select-remote {lab.ids["bob"]} {group}')
        lab.wait(f'{label} alice selects {group} for bob, who is affiliated to it',
                 lambda: lab.video('bob', 'selected_group') == group and group in lab.video('bob', 'affiliations', []))


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    prearranged(lab, 'IVG-01', 'a.test', 'alice', 'bob')
    late_entry(lab, 'IVG-02', 'a.test', 'alice')
    prearranged(lab, 'IVG-03', 'b.test', 'alice', 'bob')
    prearranged(lab, 'IVG-04', 'a.test', 'bob', 'alice')
    chat(lab, 'IVG-05', 'a.test')
    chat(lab, 'IVG-06', 'b.test')
    affiliations(lab, 'IVG-12')
    selected_for(lab, 'IVG-13')
    for number, domain, sender, manual, other in ((7, 'a.test', 'carol', 'heidi', 'bob'), (8, 'b.test', 'bob', 'grace', 'alice')):
        queue(lab, f'IVG-0{number} queue:', domain)
        reception(lab, f'IVG-0{number} reception:', sender, manual, other)
        lab.hang_up(f'IVG-0{number}', *lab.users)
    if lab.lab['priority']:
        priority(lab, 'IVG-09', 'a.test', 'alice', 'bob')
        priority(lab, 'IVG-10', 'a.test', 'bob', 'alice')
    if lab.lab['protected']:
        rekey(lab, 'IVG-11')


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-group-call', __doc__).run(body)
