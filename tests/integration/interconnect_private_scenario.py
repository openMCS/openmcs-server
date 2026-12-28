#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Private calls between two interconnected MCPTT systems (tools/interconnect-lab.py prepare ... --private-call).

The caller's system controls the call; the called user's system is its terminating participating function, which applies
the called user's profile (TS 24.379 clauses 11.1.1.4.1 and 11.1.1.3.2). Then the requests a partner's server may not
send, and a source that is no partner's (TS 23.280 clause 10.14).

Specifications: TS 24.379 V19.7.0, TS 23.280 V19.10.1 (Rel-19).
"""

import json
import subprocess

from interconnect_lab import ROOT, InterconnectLab


# ------------------------------------------------------------------------------
def active(lab, caller, callee, system):
    """One private call, controlled in the system, active at both clients with each other as peer."""
    sessions = lab.sessions(system)
    return (
        len(sessions) == 1
        and set(sessions[0].get('participants', [])) == {lab.ids[caller], lab.ids[callee]}
        and not lab.sessions('b' if system == 'a' else 'a')
        and all(lab.status(user).get('call_state') == 'active' for user in (caller, callee))
        and lab.status(caller).get('private_peer') == lab.ids[callee]
        and lab.status(callee).get('private_peer') == lab.ids[caller]
    )


# ------------------------------------------------------------------------------
def raw_message(lab, network_of, asserted, calling, called, certificate=None):
    """The status of a SIP MESSAGE sent to system b's server over TLS with system a's server certificate, from the
    network of system a's server (network_of 'server') or of another container on the common network."""
    server = lab.edge
    if network_of == 'server':
        container = subprocess.run(lab.compose('a') + ['ps', '-q', server['service']], capture_output=True, text=True,
                                   check=True).stdout.strip()  # fmt: skip
        network = f'container:{container}'
    else:
        network = lab.lab['network']
    run = subprocess.run(
        ['docker', 'run', '--rm', '-i', '--network', network, '--user', '0', '-v',
         f'{lab.directory / "a/generated/tls"}:/tls:ro', '-v', f'{ROOT / "tests/integration"}:/probe:ro',
         'openmcx-dev:0.7', 'python3', '/probe/partner_probe.py'],
        input=json.dumps(dict(service=lab.service, host=f'{server["name"]}.b.test', target=server['uri'] + 'b.test',
                              certificate=certificate or server['name'],
                              asserted=asserted, calling=calling, called=called)),
        capture_output=True, text=True, timeout=60)  # fmt: skip
    if run.returncode:
        raise RuntimeError(run.stderr.strip())
    return int(run.stdout)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for user in ('alice', 'carol', 'bob', 'dave'):
        lab.command(user, 'answer-mode auto')

    lab.command('alice', f'private {lab.ids["bob"]} auto')
    lab.wait('IPC-01 alice calls bob: controlled in a, active at both', lambda: active(lab, 'alice', 'bob', 'a'))
    lab.speech('IPC-01', 'alice', ['bob'])
    lab.speech('IPC-01', 'bob', ['alice'], 'bravo.wav')
    lab.command('bob', 'hangup')
    lab.wait('IPC-01 released by the called user', lab.idle)

    lab.command('bob', f'private {lab.ids["alice"]} auto')
    lab.wait('IPC-02 bob calls alice: controlled in b, active at both', lambda: active(lab, 'bob', 'alice', 'b'))
    lab.speech('IPC-02', 'alice', ['bob'])
    lab.speech('IPC-02', 'bob', ['alice'], 'bravo.wav')
    lab.command('bob', 'hangup')
    lab.wait('IPC-02 released by the caller', lab.idle)

    lab.command('alice', f'private {lab.ids["bob"]} manual')
    lab.wait('IPC-03 manual commencement rings in the partner system',
             lambda: lab.status('bob').get('call_state') == 'ringing')  # fmt: skip
    lab.command('bob', 'answer')
    lab.wait('IPC-03 answered', lambda: active(lab, 'alice', 'bob', 'a'))
    lab.command('alice', 'hangup')
    lab.wait('IPC-03 released', lab.idle)

    lab.command('alice', f'private {lab.ids["bob"]} manual')
    lab.wait('IPC-04 ringing', lambda: lab.status('bob').get('call_state') == 'ringing')
    lab.command('bob', 'reject')
    lab.wait('IPC-04 declined: 480 with warning 110', lab.rejected('alice', 480, '110 user declined'))
    lab.wait('IPC-04 no call left', lab.idle)

    lab.command('alice', f'private {lab.ids["heidi"]} auto')
    lab.wait('IPC-05 a user who may not be called is refused by its own system: 403 with warning 127',
             lab.rejected('alice', 403, '127 user not authorised to be called'))  # fmt: skip
    lab.command('carol', 'private sip:nobody.mcptt@b.test auto')
    lab.wait('IPC-06 an unknown user of the partner system: 404', lab.rejected('carol', 404))
    lab.command('carol', 'private sip:nobody.mcptt@c.test auto')
    lab.wait('IPC-06 a user of a system that is no partner: 404', lab.rejected('carol', 404))
    lab.wait('IPC-06 no call left', lab.idle)

    # A partner is known by its server's certificate: these checks are for a lab with SIP over TLS.
    if not lab.lab['tls']:
        print('IPC-07, IPC-08 not run: SIP without TLS (--debug-sip)', flush=True)
        return
    psi, bob = lab.edge['uri'] + 'a.test', lab.ids['bob']
    status = raw_message(lab, 'server', psi, 'sip:mallory.mcptt@b.test', bob)
    lab.check(f'IPC-07 a partner naming a user of another domain is refused ({status})', status == 403)
    status = raw_message(lab, 'server', lab.edge['uri'] + 'b.test', lab.ids['alice'], bob)
    lab.check(f'IPC-07 a partner asserting another PSI is refused ({status})', status == 403)
    status = raw_message(lab, 'interconnect', psi, lab.ids['alice'], bob)
    lab.check(f'IPC-08 a source that is no partner is refused ({status})', status == 403)


if __name__ == '__main__':
    InterconnectLab('interconnect-private-call', __doc__).run(body)
