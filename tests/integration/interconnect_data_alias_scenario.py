#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCData functional aliases over two interconnected systems (tools/interconnect-lab.py prepare ... --mcdata): the system
in an alias's domain owns it, and a message or file to it reaches a user of either system who has activated it.

Specifications: TS 24.282 V19.7.0 (Rel-19) clauses 22.2.2.2.3 to 22.2.2.2.10, 22.2.2.3, 9.2.2.4.2, 10.2.4.4.2, 20.4.2 and 24.
"""

import subprocess
import time

from interconnect_lab import InterconnectDataLab

DELIVERED = 2


# ------------------------------------------------------------------------------
def alias(name, system):
    """An alias of a system."""
    return f'sip:{name}.alias@{system}.test'


# ------------------------------------------------------------------------------
def holders(lab, name, system):
    """Who has activated an alias, as its own system knows it."""
    held = (lab.role_status(system, 'mcdata-server').get('functional_aliases') or {}).get(alias(name, system), [])
    return [next(user for user, value in lab.ids.items() if value == holder) for holder in held]


# ------------------------------------------------------------------------------
def active(lab, user, name, system):
    """The user's client has been told that the alias is active for it."""
    return alias(name, system) in (lab.data(user, 'functional_aliases') or [])


# ------------------------------------------------------------------------------
def hold(lab, label, user, name, system):
    """The user activates an alias."""
    lab.command(user, f'mcdata-fa activate {alias(name, system)}')
    lab.wait(f'{label} {user} activates {name} of system {system}',
             lambda: active(lab, user, name, system) and user in holders(lab, name, system))  # fmt: skip


# ------------------------------------------------------------------------------
def release(lab, label, user, name, system):
    """The user deactivates an alias, which leaves its owner without it."""
    lab.command(user, f'mcdata-fa deactivate {alias(name, system)}')
    lab.wait(f'{label} {user} deactivates {name} of system {system}',
             lambda: not active(lab, user, name, system) and user not in holders(lab, name, system))  # fmt: skip


# ------------------------------------------------------------------------------
def taken_over(lab, label, first, second, system):
    """The alias "duty" moves from its holder to the second user, of the other system, who is offered it."""
    hold(lab, label, first, 'duty', system)
    lab.command(second, f'mcdata-fa activate {alias("duty", system)}')
    lab.wait(f'{label} {second} is offered the take-over', lambda: alias('duty', system) in
             (lab.data(second, 'functional_aliases_take_over_possible') or []))  # fmt: skip
    lab.check(f'{label} {first} still has it', holders(lab, 'duty', system) == [first])
    lab.command(second, f'mcdata-fa takeover {alias("duty", system)}')
    lab.wait(f'{label} {second} takes it over',
             lambda: holders(lab, 'duty', system) == [second] and active(lab, second, 'duty', system))  # fmt: skip
    lab.wait(f'{label} {first} is told', lambda: not active(lab, first, 'duty', system))


# ------------------------------------------------------------------------------
def reached(lab, label, sender, name, system, holder):
    """A message, a file and an IP connection to the alias reach its holder."""
    called = alias(name, system)
    text = lab.unique(label)
    message = lab.send(f'{label} {sender} to {name} of system {system}: 202', sender, f'sds-fa delivery {called} {text}')
    lab.wait(f'{label} {holder} has it, and is told the alias', lambda: any(
        entry['from'] == lab.ids[sender] and entry.get('called_functional_alias') == called
        for entry in lab.inbox(holder, text)))
    lab.wait(f'{label} delivered: {sender} is notified', lambda: DELIVERED in lab.notified(sender, message, holder))
    name, _ = lab.make_file(sender, label, 200)
    lab.send_file(f'{label} {sender} sends it a file: 202', sender, f'fd-send fa={called} /tmp/{name}')
    lab.wait(f'{label} {holder} is offered the file', lambda: lab.offered(holder, name))
    lab.command(sender, f'ipcon fa={called}')
    lab.wait(f'{label} an IP connection with {holder}', lambda: (lab.data(sender, 'ipconn') or {}).get('state') == 'open'
             and (lab.data(holder, 'ipconn') or {}).get('state') == 'open')  # fmt: skip
    lab.command(sender, 'ipcon close')
    lab.wait(f'{label} which ends', lambda: (lab.data(holder, 'ipconn') or {}).get('state') != 'open')


# ------------------------------------------------------------------------------
def presented(lab, label, sender, name, system, recipient):
    """The recipient sees the sender's alias, which the sender's own system vouches for."""
    lab.command(sender, f'mcdata-fa use {alias(name, system)}')
    text = lab.unique(label)
    lab.send(f'{label} {sender} writes as {name} of system {system}: 202', sender, f'sds {lab.ids[recipient]} {text}')
    lab.wait(f'{label} {recipient} sees the alias', lambda: any(
        entry.get('functional_alias') == alias(name, system) for entry in lab.inbox(recipient, text)))
    lab.command(sender, 'mcdata-fa use none')


# ------------------------------------------------------------------------------
def nobody(lab, label, sender, name, system):
    """No user is named for the alias, neither for a message nor for a file."""
    warning = '145 unable to determine called party'
    lab.send(f'{label} nobody has {name} of system {system}: 403', sender, f'sds-fa {alias(name, system)} lost', 403,
             warning)  # fmt: skip
    file, _ = lab.make_file(sender, label, 100)
    lab.send_file(f'{label} a file likewise', sender, f'fd-send fa={alias(name, system)} /tmp/{file}', 403, warning)


# ------------------------------------------------------------------------------
def restarted(lab, label, system):
    """The MCData server of a system restarts, and has nothing in memory."""
    before = lab.role_status(system, 'mcdata-server').get('instance_id')
    subprocess.run([*lab.compose(system), 'restart', '-t', '1', 'mcdata-server'], check=True, capture_output=True)
    lab.wait(f'{label} the MCData server of system {system} is back',
             lambda: lab.role_status(system, 'mcdata-server').get('instance_id') not in (None, before))  # fmt: skip


# ------------------------------------------------------------------------------
def not_followed(lab):
    """alice may not see the aliases of a partner's user: her own system says so."""
    bob = lab.ids['bob']
    lab.command('alice', f'mcdata-fa watch {bob}')
    lab.wait('IDA-14 alice has no right: 403',
             lambda: lab.data('alice', 'alias_follow_result') == dict(target=bob, status=403))  # fmt: skip
    refusal = dict(user_id=lab.ids['alice'], request='functional-alias-subscription', status=403)
    lab.check('IDA-14 from her own system', lab.logged_by('a', 'mcdata_rejected', **refusal))
    lab.check('IDA-14 which asks nothing of the partner', not lab.logged_by('b', 'mcdata_rejected', **refusal) and
              not lab.logged_by('a', 'mcdata_affiliation_subscription_relayed', user_id=lab.ids['alice'], target=bob))  # fmt: skip


# ------------------------------------------------------------------------------
def follow(lab):
    """TS 24.282 clauses 22.2.2.2.4 and 22.2.2.2.8 to 22.2.2.2.10: the aliases of a partner's user, and the users of a
    partner's alias, followed. carol has "duty" of system a and "patrol" of system b."""
    carol, duty, patrol = lab.ids['carol'], alias('duty', 'a'), alias('patrol', 'b')
    seen = lambda user: set((lab.data(user, 'user_aliases') or {}).get(carol) or {})  # noqa: E731
    users = lambda: (lab.data('carol', 'alias_users') or {}).get(patrol)  # noqa: E731
    lab.command('dave', f'mcdata-fa watch {carol}')
    lab.wait('IDA-13 dave sees the aliases of carol', lambda: seen('dave') == {duty, patrol})
    release(lab, 'IDA-13', 'carol', 'duty', 'a')
    lab.wait('IDA-13 dave sees the change', lambda: seen('dave') == {patrol})
    lab.command('dave', f'mcdata-fa unwatch {carol}')
    lab.wait('IDA-13 dave stops', lambda: lab.logged_by('a', 'mcdata_functional_alias_unsubscribed', target=carol))
    hold(lab, 'IDA-13', 'carol', 'duty', 'a')
    time.sleep(1)
    lab.check('IDA-13 and is told no more', seen('dave') == {patrol})

    if lab.follows_others:
        not_followed(lab)

    hold(lab, 'IDA-15', 'bob', 'patrol', 'b')
    lab.command('carol', f'mcdata-fa follow {patrol}')
    lab.wait('IDA-15 carol sees who has patrol of system b', lambda: sorted(users() or []) == sorted([lab.ids['bob'], carol]))
    release(lab, 'IDA-15', 'bob', 'patrol', 'b')
    lab.wait('IDA-15 carol sees bob leave', lambda: users() == [carol])
    lab.command('carol', f'mcdata-fa unfollow {patrol}')
    # The server's own subscriptions to the alias name a user.
    lab.wait('IDA-15 carol stops', lambda: lab.logged_by('b', 'mcdata_functional_alias_peer_notified', alias=patrol,
                                                         terminated=True, user_id=''))  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    taken_over(lab, 'IDA-01', 'alice', 'dave', 'b')
    taken_over(lab, 'IDA-02', 'bob', 'carol', 'a')
    # The first user of each system may only send to users of a list, which names no alias (clause 9.2.2.3.1 step 7 c)).
    lab.send('IDA-03 alice may not send to an alias: 403', 'alice', f'sds-fa {alias("duty", "b")} no', 403, '229')
    reached(lab, 'IDA-03', 'carol', 'duty', 'b', 'dave')
    reached(lab, 'IDA-04', 'dave', 'duty', 'a', 'carol')
    # A user of the asking system has the partner's alias.
    hold(lab, 'IDA-05', 'carol', 'patrol', 'b')
    lab.check('IDA-05 carol keeps the alias of system a', holders(lab, 'duty', 'a') == ['carol'])
    reached(lab, 'IDA-05', 'dave', 'patrol', 'b', 'carol')
    presented(lab, 'IDA-06', 'carol', 'duty', 'a', 'bob')
    presented(lab, 'IDA-06', 'carol', 'patrol', 'b', 'bob')
    # An ad hoc group message that lists the alias reaches every holder.
    hold(lab, 'IDA-07', 'bob', 'patrol', 'b')
    text = lab.unique('IDA-07')
    lab.send('IDA-07 alice to an ad hoc group of the holders: 202', 'alice', f'sds-adhoc {alias("patrol", "b")} {text}')
    lab.wait('IDA-07 carol and bob have it', lambda: all(lab.inbox(user, text) for user in ('carol', 'bob')))
    lab.check('IDA-07 nobody else has', not lab.inbox('dave', text))
    release(lab, 'IDA-08', 'bob', 'patrol', 'b')
    # What the owner does not give the partner's users, and an alias nobody has.
    lab.command('alice', f'mcdata-fa activate {alias("closed", "b")}')
    lab.wait('IDA-09 closed of system b is refused to alice',
             lambda: lab.logged_by('a', 'mcdata_functional_alias_onward_refused', alias=alias('closed', 'b')))  # fmt: skip
    lab.check('IDA-09 alice does not have it', not active(lab, 'alice', 'closed', 'b') and not holders(lab, 'closed', 'b'))
    nobody(lab, 'IDA-09', 'carol', 'closed', 'b')
    release(lab, 'IDA-10', 'dave', 'duty', 'b')
    nobody(lab, 'IDA-10', 'carol', 'duty', 'b')
    # A restart of the owner: the holder's system activates the alias there again.
    follow(lab)
    restarted(lab, 'IDA-11', 'b')
    lab.wait('IDA-11 carol has patrol of system b again', lambda: holders(lab, 'patrol', 'b') == ['carol'], 40)
    # A restart of the holder's system, which no longer knows its users: the owner gives the alias to nobody.
    restarted(lab, 'IDA-12', 'a')
    lab.wait('IDA-12 nobody has patrol of system b', lambda: not holders(lab, 'patrol', 'b'), 40)


if __name__ == '__main__':
    InterconnectDataLab('interconnect-data-alias', __doc__).run(body)
