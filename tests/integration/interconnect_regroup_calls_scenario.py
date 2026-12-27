#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Emergency calls, the participant list and several talkers in calls of two interconnected systems, in a lab of
tools/interconnect-lab.py: on a regroup, whose emergency calls go to its controlling function directly, and in a
multi-talker group both systems share.

Specifications: TS 24.379 clauses 6.3.4.1.4, 10.1.1.4.2, 10.1.1.5.2.2, 10.1.2.4.1.1, 10.1.3.4.3 and 10.1.3.5; TS 24.380
clause 6.3.4; TS 24.481 clause 7.2.2.
"""

import time

from interconnect_chat_scenario import joins, listed
from interconnect_lab import InterconnectLab, USERS
from interconnect_regroup_scenario import OPERATIONS, create, in_call, regroup, released, remove, select

TALK = 'sip:shared-talk@{}.test'


# ------------------------------------------------------------------------------
def priority(lab, users, value):
    """These users see the call in this state: normal, emergency or imminent."""
    return all(lab.status(user).get('priority') == value for user in users)


# ------------------------------------------------------------------------------
def emergency(lab, label, caller, listener, everyone, kind='emergency'):
    """An emergency or imminent peril call of the caller reaches everybody in that state."""
    lab.command(caller, f'call {kind}')
    lab.wait(f'{label} {kind} call of {caller} reaches everybody',
             lambda: in_call(lab, everyone) and priority(lab, everyone, kind))  # fmt: skip
    lab.speech(label, caller, [listener, *(user for user in ('erin', 'frank') if user != caller)])
    lab.speech(label, listener, [caller], 'bravo.wav')
    lab.command(caller, f'{kind} off')
    lab.wait(f'{label} {caller} ends the state', lambda: priority(lab, [caller], 'normal'))
    released(lab, label)


# ------------------------------------------------------------------------------
def together(lab, label, group):
    """Two users of different systems talk at once in the multi-talker group, and a third may not."""
    users = ('alice', 'carol', 'bob', 'dave')
    select(lab, label, dict.fromkeys(users, group))
    lab.command('alice', 'call')
    lab.wait(f'{label} a call of both systems', lambda: in_call(lab, users))
    for user in ('alice', 'bob'):
        lab.command(user, 'ptt /artifacts/speech/alpha.wav')
    pair = {lab.ids['alice'], lab.ids['bob']}
    lab.wait(f'{label} alice and bob talk at once', lambda: all(lab.status(one).get('talking') for one in ('alice', 'bob')))
    lab.wait(f'{label} carol and dave hear both',
             lambda: all(pair <= set(lab.status(one).get('talkers') or []) for one in ('carol', 'dave')))  # fmt: skip
    lab.command('dave', 'ptt /artifacts/speech/bravo.wav')
    time.sleep(1.5)  # long enough for a grant, short of the end of the two talkers' speech
    lab.check(f'{label} dave does not talk as well', not lab.status('dave').get('talking')
              and all(lab.status(one).get('talking') for one in ('alice', 'bob')))  # fmt: skip
    lab.wait(f'{label} both are done', lambda: not any(lab.status(one).get('talking') for one in ('alice', 'bob')))
    released(lab, label)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    everyone, both = lab.users, [OPERATIONS['a'], OPERATIONS['b']]
    for user in everyone:
        lab.command(user, 'answer-mode auto')
    select(lab, 'IRE-01', {user: OPERATIONS[USERS[user][0]] for user in everyone})
    first = regroup('a', 31)
    create(lab, 'IRE-01', 'alice', first, both, everyone)
    select(lab, 'IRE-01', dict.fromkeys(everyone, first))
    # Who is in the call, for the users of both systems (clauses 10.1.3.4 and 10.1.3.5).
    lab.command('alice', 'call')
    lab.wait('IRE-01 a call reaches everybody', lambda: in_call(lab, everyone))
    lab.wait('IRE-01 alice and dave have the full participant list',
             lambda: all(listed(lab, user, everyone) for user in ('alice', 'dave')))  # fmt: skip
    for gone in ('heidi', 'grace'):
        lab.command(gone, 'hangup')
    rest = [user for user in everyone if user not in ('heidi', 'grace')]
    lab.wait('IRE-02 both are told who left, in either system',
             lambda: all(listed(lab, user, rest) for user in ('alice', 'dave')))  # fmt: skip
    released(lab, 'IRE-02')
    if lab.lab['priority']:
        emergency(lab, 'IRE-03', 'alice', 'bob', everyone)
        emergency(lab, 'IRE-04', 'bob', 'alice', everyone)
        emergency(lab, 'IRE-05', 'dave', 'carol', everyone, 'imminent')
    remove(lab, 'IRE-06', 'alice', first)
    if lab.lab['priority']:
        # A chat group call: an emergency invites those who have not joined it.
        chat = regroup('a', 32)
        select(lab, 'IRE-07', {user: OPERATIONS[USERS[user][0]] for user in everyone})
        create(lab, 'IRE-07', 'alice', chat, both, everyone, 'regroup-chat')
        select(lab, 'IRE-07', dict.fromkeys(everyone, chat))
        for user in ('carol', 'dave'):
            joins(lab, 'IRE-07', user)
        lab.command('alice', 'chat emergency')
        lab.wait('IRE-07 an emergency of alice calls the others', lambda: in_call(lab, everyone))
        lab.speech('IRE-07', 'alice', ['carol', 'dave', 'bob'])
        lab.speech('IRE-07', 'dave', ['alice', 'bob'], 'bravo.wav')
        lab.command('alice', 'emergency off')
        lab.wait('IRE-07 alice ends the emergency', lambda: priority(lab, ['alice'], 'normal'))
        released(lab, 'IRE-07')
        remove(lab, 'IRE-07', 'alice', chat)
    if getattr(lab, 'one_talker', False):
        print('IRE-08 and IRE-09 not run: a client without multi-talker floor control', flush=True)
        return
    together(lab, 'IRE-08', TALK.format('a'))
    together(lab, 'IRE-09', TALK.format('b'))


if __name__ == '__main__':
    InterconnectLab('interconnect-regroup-calls', __doc__).run(body)
