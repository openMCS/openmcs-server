#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""MCVideo calls to a user of a partner system (tools/interconnect-lab.py prepare ... --mcvideo --private-call; the same
with --protected and --priority): private calls, one-to-one video push and pull, ambient viewing calls and the remote
start of a transmission.

The caller's system controls the call; the called user's system is its terminating participating function, which applies
the called user's profile (TS 24.281 clauses 10.2.2.3.2, 12.2.3.1.2, 13.2.3.1.2 and 15.3.2.1). Then the requests a
partner's server may not send, and a source that is no partner's (TS 23.280 clause 10.14).

Specifications: TS 24.281 V19.6.0, TS 24.581 V19.2.0, TS 23.280 V19.10.1, TS 33.180 V19.4.0 (Rel-19).
"""

from interconnect_lab import USERS, InterconnectVideoLab
from interconnect_private_scenario import raw_message


# ------------------------------------------------------------------------------
def active(lab, caller, callee):
    """One call, controlled in the caller's system, active at both clients; in a protected lab under one key."""
    system = USERS[caller][0]
    sessions = lab.sessions(system)
    keys = {lab.video(user, 'private_key_id') for user in (caller, callee)}
    return (
        len(sessions) == 1
        and set(sessions[0].get('participants', [])) == {lab.ids[caller], lab.ids[callee]}
        and not lab.sessions('b' if system == 'a' else 'a')
        and lab.active(caller, callee)
        and (not lab.lab['protected'] or (len(keys) == 1 and None not in keys))
        and all(lab.video(user, 'call_protected', False) is lab.lab['protected'] for user in (caller, callee))
    )


# ------------------------------------------------------------------------------
def private(lab, label, caller, callee, mode, ends='caller'):
    """A private call with transmissions in both directions; the caller or the called user releases it."""
    lab.command(caller, f'mcvideo-private {lab.ids[callee]} {mode}')
    lab.wait(f'{label} {caller} calls {callee}: controlled in {USERS[caller][0]}, active at both',
             lambda: active(lab, caller, callee))  # fmt: skip
    lab.pictures(label, caller, [callee])
    lab.pictures(label, callee, [caller])
    lab.hang_up(label, caller if ends == 'caller' else callee)


# ------------------------------------------------------------------------------
def one_way(lab, label, caller, command, sender, viewer):
    """A call whose transmission begins with it, in one direction only: push, pull and ambient viewing."""
    lab.command(caller, command)
    lab.wait(f'{label} active', lambda: lab.active(sender, viewer))
    lab.pictures(label, sender, [viewer], ask=False, end=False)
    lab.check(f'{label} {viewer} sends no video', not lab.video(viewer, 'transmitting'))
    lab.hang_up(label, caller)


# ------------------------------------------------------------------------------
def services(lab, label, caller, other):
    """The one-to-one video push and pull, and ambient viewing started by the viewer (remote) and by the one viewed."""
    target = lab.ids[other]
    one_way(lab, f'{label} push:', caller, f'mcvideo-push {target} auto', caller, other)
    one_way(lab, f'{label} pull:', caller, f'mcvideo-pull {target} auto', other, caller)
    one_way(lab, f'{label} remote viewing:', caller, f'mcvideo-ambient {target} remote', other, caller)
    one_way(lab, f'{label} local viewing:', caller, f'mcvideo-ambient {target} local', caller, other)


# ------------------------------------------------------------------------------
def remote_transmission(lab, label, caller, other):
    """TS 24.581 clauses 9.2.22 to 9.2.25: the caller starts and ends the transmission of the partner's user."""
    lab.command(caller, f'mcvideo-private {lab.ids[other]} auto')
    lab.wait(f'{label} active', lambda: active(lab, caller, other))
    lab.command(caller, f'mcvideo-remote-transmit {lab.ids[other]}')
    lab.pictures(f'{label} started from afar:', other, [caller], ask=False, end=False)
    lab.command(caller, f'mcvideo-remote-cancel {lab.ids[other]}')
    lab.wait(f'{label} ended from afar', lambda: not lab.video(other, 'transmitting'))
    lab.hang_up(label, caller)


# ------------------------------------------------------------------------------
def refusals(lab):
    """What the called user's system refuses, and users nobody knows."""
    heidi = lab.ids['heidi']
    for label, command in (('private', f'mcvideo-private {heidi} auto'), ('push', f'mcvideo-push {heidi} auto'),
                           ('pull', f'mcvideo-pull {heidi} auto'), ('viewing', f'mcvideo-ambient {heidi} remote')):  # fmt: skip
        lab.refused(f'IVP-08 {label}: a user who may not be called is refused by their own system', 'alice', command,
                    403, '127 user not authorised to be called')  # fmt: skip
    lab.refused('IVP-08 a user who accepts calls of one user only', 'bob', f'mcvideo-private {lab.ids["erin"]} auto', 403,
                '159 user not authorised to be called by this originating user')  # fmt: skip
    unknown = 'sip:nobody.mcvideo@b.test'
    lab.refused('IVP-09 an unknown user of the partner system', 'carol', f'mcvideo-private {unknown} auto', 480,
                '146 T-PF unable to determine the service settings')  # fmt: skip
    lab.refused('IVP-09 pulled from', 'carol', f'mcvideo-pull {unknown} auto', 404)
    lab.refused('IVP-09 a user of a system that is no partner', 'carol', 'mcvideo-private sip:nobody.mcvideo@c.test auto', 480)
    lab.wait('IVP-09 no call left', lab.idle)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    private(lab, 'IVP-01', 'alice', 'bob', 'auto')
    private(lab, 'IVP-02', 'bob', 'alice', 'auto', ends='callee')

    for label, answer in (('IVP-03', 'answer'), ('IVP-04', 'reject')):
        lab.command('alice', f'mcvideo-private {lab.ids["bob"]} manual')
        lab.wait(f'{label} manual commencement rings in the partner system',
                 lambda: lab.video('bob', 'call_state') == 'ringing')  # fmt: skip
        lab.command('bob', f'mcvideo-{answer}')
        if answer == 'answer':
            lab.wait(f'{label} answered', lambda: active(lab, 'alice', 'bob'))
            lab.hang_up(label, 'alice')
        else:
            lab.wait(f'{label} declined: 480 with warning 110', lambda: lab.idle() and (
                lab.video('alice', 'last_call') or {}).get('status') == 480
                and '110 user declined' in lab.video('alice', 'last_call')['warning'])  # fmt: skip

    lab.command('alice', f'mcvideo-private {lab.ids["bob"]} auto no-control')
    lab.wait('IVP-05 without transmission control: active', lambda: active(lab, 'alice', 'bob'))
    before = {user: lab.video(user, 'frames_received', 0) for user, sender in (('alice', 'bob'), ('bob', 'alice'))
              if sender not in lab.without_camera}  # fmt: skip
    lab.wait('IVP-05 video in both directions at once',
             lambda: all(lab.video(user, 'frames_received', 0) >= before[user] + 15 for user in before), 40)  # fmt: skip
    lab.hang_up('IVP-05', 'alice')

    if lab.lab['priority']:
        lab.command('alice', f'mcvideo-private {lab.ids["bob"]} auto emergency')
        lab.wait('IVP-06 emergency private call: both users are told', lambda: active(lab, 'alice', 'bob') and all(
            lab.video(user, 'priority') == 'emergency' for user in ('alice', 'bob')))  # fmt: skip
        lab.pictures('IVP-06', 'bob', ['alice'])
        lab.hang_up('IVP-06', 'alice')
        # TS 24.281 annex G.1: the user's emergency state outlives the call; it would make her next group call one.
        lab.command('alice', 'mcvideo-emergency off')

    services(lab, 'IVP-07 alice to bob,', 'alice', 'bob')
    services(lab, 'IVP-07 bob to carol,', 'bob', 'carol')
    refusals(lab)
    remote_transmission(lab, 'IVP-10', 'alice', 'bob')

    # A partner is known by its server's certificate: these checks are for a lab with SIP over TLS.
    if not lab.lab['tls']:
        print('IVP-11 not run: SIP without TLS (--debug-sip)', flush=True)
        return
    psi, bob = lab.edge['uri'] + 'a.test', lab.ids['bob']
    for label, source, asserted, calling in (
            ('a partner naming a user of another domain', 'server', psi, 'sip:mallory.mcvideo@b.test'),
            ('a partner asserting another PSI', 'server', lab.edge['uri'] + 'b.test', lab.ids['alice']),
            ('a source that is no partner', 'interconnect', psi, lab.ids['alice'])):  # fmt: skip
        status = raw_message(lab, source, asserted, calling, bob)
        lab.check(f'IVP-11 {label} is refused ({status})', status == 403)


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-private-call', __doc__).run(body)
