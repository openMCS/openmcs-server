#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Services aimed at one user of a partner MCPTT system (tools/interconnect-lab.py prepare ... --private-call).

The requester's own system checks the right in the requester's profile; a request about a private call is controlled
there, one about a group in the system of the group, and the target's system passes it to the target's client. A partner's
user is known by the domain of the MCPTT ID, without any call or affiliation before: the first checks run on servers that
have not met the target.

Specifications: TS 24.379 V19.7.0 (Rel-19), clauses 9.2.2.2, 10.1.4, 10.1.5, 11.1.5 to 11.1.8 and 18.
"""

from interconnect_lab import InterconnectLab

SHARED = {'a': 'sip:shared@a.test', 'b': 'sip:shared@b.test'}
UNKNOWN = 'sip:nobody.mcptt@b.test'


# ------------------------------------------------------------------------------
def refused(lab, user, code, warning=''):
    """A predicate: the user's last service request was refused with the status code and the Warning text."""

    def check():
        result = lab.status(user).get('last_service_result') or {}
        return result.get('status') == code and warning in (result.get('warning') or '')

    return check


# ------------------------------------------------------------------------------
def outcome(lab, user, kind):
    """A predicate: the user has been told that the request of the kind succeeded."""
    return lambda: (lab.status(user).get('service_outcomes') or {}).get(kind) == 'success'


# ------------------------------------------------------------------------------
def talking_to(lab, one, other):
    """The two users are in a private call with each other."""
    return all(lab.status(user).get('call_state') == 'active' and lab.status(user).get('private_peer') == lab.ids[peer]
               for user, peer in ((one, other), (other, one)))  # fmt: skip


# ------------------------------------------------------------------------------
def release(lab, label, user):
    """The user ends the call; nobody is in one."""
    lab.command(user, 'hangup')
    lab.wait(f'{label} released', lab.idle, 30)


# ------------------------------------------------------------------------------
def select(lab, users, group):
    """The users select the group and are affiliated to it."""
    for user in users:
        lab.command(user, f'group {group}')
        lab.command(user, 'affiliate')
    lab.wait(f'{", ".join(users)} affiliated to {group}',
             lambda: all(lab.status(user).get('group_id') == group and lab.status(user).get('affiliated')
                         for user in users), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def call_back(lab, label, requester, target):
    """TS 24.379 clause 11.1.5: the request, its confirmation, the call back, and a request cancelled."""
    ids = lab.ids
    sent = lambda: lab.status(requester).get('callback_requests_sent') or {}  # noqa: E731
    received = lambda: lab.status(target).get('callback_requests_received') or {}  # noqa: E731
    lab.command(requester, f'callback {ids[target]} high')
    lab.wait(f'{label} {target} has the request of {requester}',
             lambda: received().get(ids[requester], {}).get('urgency') == 'high')  # fmt: skip
    lab.wait(f'{label} confirmed to {requester}', lambda: sent().get(ids[target]) == 'PCCB-I3: confirmed')
    lab.command(target, f'callback-fulfil {ids[requester]}')
    lab.wait(f'{label} {target} calls back', lambda: lab.status(requester).get('call_state') == 'ringing')
    lab.command(requester, 'answer')
    lab.wait(f'{label} connected', lambda: talking_to(lab, requester, target))
    lab.wait(f'{label} no request left', lambda: not sent() and not received())
    release(lab, label, target)
    lab.command(requester, f'callback {ids[target]}')
    lab.wait(f'{label} another request confirmed', lambda: sent().get(ids[target]) == 'PCCB-I3: confirmed')
    lab.command(requester, f'callback-cancel {ids[target]}')
    lab.wait(f'{label} cancelled at both', lambda: not sent() and not received())


# ------------------------------------------------------------------------------
def private_calls(lab):
    """TS 24.379 clauses 11.1.6 to 11.1.8: remotely initiated calls, ambient listening and transfer."""
    ids = lab.ids
    for called in ('carol', 'alice'):
        lab.command('carol', f'remote-call {ids["dave"]} {ids[called]} auto')
        lab.wait(f'ICS-02 dave calls {called} at the request of carol', lambda: talking_to(lab, 'dave', called))  # noqa: B023
        if called != 'carol':  # no report to the called user itself (clause 11.1.7.2.2, NOTE)
            lab.wait('ICS-02 carol told of the success',
                     outcome(lab, 'carol', 'remotely-initiated-private-call-response'))  # fmt: skip
        release(lab, 'ICS-02', 'dave')
    lab.command('erin', f'remote-call {ids["dave"]} {ids["erin"]} auto')
    lab.wait('ICS-02 erin may not: 403 with warning 158', refused(lab, 'erin', 403, '158 '))
    lab.command('carol', f'remote-call {UNKNOWN} {ids["carol"]} auto')
    lab.wait('ICS-02 a user the partner does not know: 404', refused(lab, 'carol', 404))

    lab.command('carol', f'ambient remote {ids["bob"]}')
    lab.wait('ICS-03 carol listens to bob', lambda: (lab.status('carol').get('ambient') or {}) != {}
             and lab.status('carol').get('call_state') == 'active' and len(lab.sessions('a')) == 1)  # fmt: skip
    release(lab, 'ICS-03', 'carol')

    # The call is controlled in the caller's system: in a's, then in b's, which gets alice's request from a's server.
    for label, caller, called in (('ICS-04', 'alice', 'bob'), ('ICS-05', 'bob', 'alice')):
        lab.command(caller, f'private {ids[called]} auto')
        lab.wait(f'{label} {caller} calls {called}', lambda: talking_to(lab, 'alice', 'bob'))
        lab.command('alice', f'transfer {ids["dave"]}')
        lab.wait(f'{label} alice transfers bob to dave', lambda: talking_to(lab, 'bob', 'dave'))
        lab.wait(f'{label} alice out of the call', lambda: lab.status('alice').get('call_state') == 'idle')
        release(lab, label, 'bob')

    lab.command('alice', f'private {ids["bob"]} manual')
    lab.wait('ICS-05 alice calls bob in manual commencement', lambda: lab.status('bob').get('call_state') == 'ringing')
    lab.command('bob', 'answer')
    lab.wait('ICS-05 answered', lambda: talking_to(lab, 'alice', 'bob'))
    lab.command('alice', f'transfer {ids["carol"]}')
    lab.wait('ICS-05 alice transfers bob to carol', lambda: lab.status('carol').get('call_state') == 'ringing')
    lab.command('carol', 'answer')
    lab.wait('ICS-05 bob talks to carol', lambda: talking_to(lab, 'bob', 'carol'))
    lab.wait('ICS-05 alice told of the success', lambda: lab.status('alice').get('call_state') == 'idle'
             and outcome(lab, 'alice', 'transfer-private-call-response')())  # fmt: skip
    release(lab, 'ICS-05', 'bob')


# ------------------------------------------------------------------------------
def affiliations(lab):
    """TS 24.379 clauses 9.2.2.2.8 to 9.2.2.2.10: the affiliations of a partner's user seen and changed."""
    bob, group = lab.ids['bob'], SHARED['b']
    seen = lambda: (lab.status('alice').get('target_affiliations') or {}).get(bob, {})  # noqa: E731
    joined = lambda: group in lab.role_status('b', 'mcptt-server').get('affiliations', {}).get(bob, [])  # noqa: E731
    lab.command('alice', f'affiliation-subscribe {bob}')
    lab.wait('ICS-06 alice sees the affiliations of bob', lambda: 'sip:operations@b.test' in str(seen()))
    lab.command('alice', f'affiliate-remote {bob} {group} affiliate mandatory')
    lab.wait('ICS-06 alice affiliates bob', joined)
    lab.wait('ICS-06 alice sees it', lambda: group in str(seen()))
    lab.command('alice', f'affiliate-remote {bob} {group} deaffiliate mandatory')
    lab.wait('ICS-06 and de-affiliates bob', lambda: not joined())
    lab.command('alice', f'affiliate-remote {bob} {group} affiliate negotiated')
    lab.wait('ICS-07 alice asks bob to affiliate', lambda: group in str(lab.status('bob').get('affiliation_command')))
    lab.command('bob', 'affiliation-accept')
    lab.wait('ICS-07 bob accepts', joined)
    lab.command('erin', f'affiliation-subscribe {bob}')
    lab.wait('ICS-06 erin may not: 403',
             lambda: lab.logged('erin', 'target_affiliation_subscription', target=bob, status=403))  # fmt: skip


# ------------------------------------------------------------------------------
def group_requests(lab):
    """TS 24.379 clauses 10.1.4 and 10.1.5: the group's system controls the request."""
    everyone = ('alice', 'carol', 'bob', 'dave')
    for label, system in (('ICS-08', 'a'), ('ICS-09', 'b')):
        group = SHARED[system]
        select(lab, everyone, group)
        lab.command('alice', f'remote-group-call {lab.ids["bob"]} {group}')
        lab.wait(f'{label} bob calls {group} at the request of alice',
                 lambda: all(lab.status(user).get('call_state') == 'active' for user in everyone)
                 and lab.sessions(system) and not lab.sessions('b' if system == 'a' else 'a'))  # fmt: skip
        lab.wait(f'{label} alice told of the success', outcome(lab, 'alice', 'remotely-initiated-group-call-response'))
        lab.speech(label, 'bob', ['alice', 'carol', 'dave'])
        release(lab, label, 'bob')
        lab.command('erin', f'remote-group-call {lab.ids["bob"]} {group}')
        lab.wait(f'{label} erin may not: 403 with warning 157', refused(lab, 'erin', 403, '157 '))
    for label, group in (('ICS-10', SHARED['a']), ('ICS-11', SHARED['b'])):
        lab.command('alice', f'remote-select {lab.ids["bob"]} {group}')
        lab.wait(f'{label} alice selects {group} for bob', lambda: lab.status('bob').get('group_id') == group)
        lab.wait(f'{label} bob affiliated to it', lambda: lab.status('bob').get('affiliated'))


# ------------------------------------------------------------------------------
def remote_floor(lab):
    """TS 24.379 clause 18: the floor request of a user in an emergency call, triggered from the other system."""
    for label, system in (('ICS-12', 'a'), ('ICS-13', 'b')):
        group = SHARED[system]
        select(lab, ('alice', 'carol', 'bob', 'dave'), group)
        lab.command('bob', 'call emergency')
        lab.wait(f'{label} emergency call of bob on {group}',
                 lambda: all(lab.status(user).get('call_state') == 'active' for user in ('alice', 'bob')))  # fmt: skip
        lab.command('alice', f'remote-floor {lab.ids["bob"]} {group}')
        lab.wait(f'{label} alice has bob ask for the floor', lambda: lab.status('bob').get('talking'))
        lab.command('bob', 'release')
        release(lab, label, 'bob')


# ------------------------------------------------------------------------------
def emergency_private_call(lab):
    """TS 24.379 clause 6.2.8.3: an emergency private call to a partner's user. A protected one is keyed again after a
    KMS Redirect Response (TS 33.180 clause 5.2.8.2.5) and stays an emergency call."""
    lab.command('alice', f'private {lab.ids["bob"]} auto emergency')
    lab.wait('ICS-14 emergency private call of alice to bob', lambda: talking_to(lab, 'alice', 'bob'))
    lab.wait('ICS-14 an emergency at both', lambda: all(
             'in-progress' in (lab.status(user).get('private_priority_state') or '') for user in ('alice', 'bob')))  # fmt: skip
    release(lab, 'ICS-14', 'alice')


# ------------------------------------------------------------------------------
def forwarding(lab):
    """TS 24.379 clauses 11.1.1.3.2 steps 4 and 6, 6.3.2.5, 6.3.2.6 and 11.1.9: the calls of one system's user to a
    user of the other who forwards them: at once (frank), on no answer (erin) and by hand (dave)."""
    ids = lab.ids

    def forwarded(caller, by, target, reason):
        lab.wait(f'ICS-15 {caller} is asked to call {target}: {by}, {reason}',
                 lambda: {'reason': reason, 'by': ids[by]}.items()
                 <= (lab.status(caller).get('last_forwarding') or {}).items(), 20)  # fmt: skip
        lab.wait(f'ICS-15 {target} rings', lambda: lab.status(target).get('call_state') == 'ringing')
        lab.check(f'ICS-15 {by} out of it', lab.status(by).get('call_state') == 'idle')
        lab.command(target, 'answer')
        lab.wait(f'ICS-15 {caller} talks to {target}', lambda: talking_to(lab, caller, target))
        release(lab, 'ICS-15', caller)

    lab.command('alice', f'private {ids["frank"]} manual')
    forwarded('alice', 'frank', 'dave', 'immediate')
    lab.command('erin', 'answer-mode manual')
    lab.command('bob', f'private {ids["erin"]} manual')
    lab.wait('ICS-15 erin rings', lambda: lab.status('erin').get('call_state') == 'ringing')
    forwarded('bob', 'erin', 'carol', 'no-answer')
    lab.command('alice', f'private {ids["dave"]} manual')
    lab.wait('ICS-15 dave rings', lambda: lab.status('dave').get('call_state') == 'ringing')
    lab.command('dave', f'forward {ids["carol"]}')
    forwarded('alice', 'dave', 'carol', 'manual-input')
    lab.wait('ICS-15 dave told of the success', outcome(lab, 'dave', 'forward-private-call-response'))


# ------------------------------------------------------------------------------
def adhoc_call(lab):
    """TS 24.379 clauses 17.4.2.1.1 and 17.3.2.1.2: an ad hoc group call of listed users of both systems."""
    for caller, others in (('alice', ('carol', 'bob')), ('bob', ('dave', 'alice'))):
        if lab.lab.get('protected'):
            lab.adhoc_refused(f'ICS-16 ad hoc call of {caller}', caller, others)
            continue
        users = (caller, *others)
        lab.command(caller, 'adhoc ' + ' '.join(lab.ids[user] for user in others))
        lab.wait(f'ICS-16 ad hoc call of {caller} with {" and ".join(others)}',
                 lambda: all(lab.status(user).get('call_state') == 'active' for user in users))  # noqa: B023 # fmt: skip
        lab.speech('ICS-16', caller, others)
        lab.speech('ICS-16', others[1], (caller, others[0]), 'bravo.wav')
        release(lab, 'ICS-16', caller)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for user in ('alice', 'carol', 'bob', 'dave'):
        lab.command(user, 'answer-mode auto')
    call_back(lab, 'ICS-01', 'alice', 'bob')
    call_back(lab, 'ICS-01', 'dave', 'carol')
    private_calls(lab)
    forwarding(lab)
    adhoc_call(lab)
    affiliations(lab)
    group_requests(lab)
    if lab.lab.get('priority'):
        remote_floor(lab)
        emergency_private_call(lab)
    else:
        print('ICS-12 to ICS-14 not run: a lab without emergency calls (--priority)', flush=True)


if __name__ == '__main__':
    InterconnectLab('interconnect-services', __doc__).run(body)
