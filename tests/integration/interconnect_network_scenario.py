#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The partner system chosen by the registered network (tools/interconnect-lab.py prepare ... --private-call --migration).

The PLMN codes of the <HPLMN> and <VPLMN> elements of the UE initial configuration documents tell which system is for the
network alice's client is in (TS 24.484 clause 4.2.2.1.2). The lab's client is told the network, and acts when it has stayed the
same for five seconds.

Specifications: TS 24.484 V19.7.0, TS 24.379 V19.7.0 (Rel-19).
"""

import time

from interconnect_lab import USERS, InterconnectLab
from interconnect_migration_scenario import in_service, migration
from xcap_probe import xcap

HOME, THERE, NOBODYS = '001-01', '001-02', '999-99'
SETTLED = 9  # s: longer than the network has to stay the same, and the client's own steps


# ------------------------------------------------------------------------------
def choice(lab, key):
    """What the client's status says of the choice: its mode, network and systems."""
    return (lab.status('alice').get('migration_choice') or {}).get(key)


# ------------------------------------------------------------------------------
def moved(lab, label, plmn, system):
    """The network changes, and alice goes to the system for it by herself ("" for her own)."""
    lab.command('alice', f'network {plmn}')
    lab.wait(f'{label} network {plmn}: alice in service in {system or "a.test"}', lambda: in_service(lab, 'alice', system), 60)
    lab.wait(f'{label} both systems know', lambda: bool(migration(lab, 'a').get('away')) == bool(system)
             and bool(migration(lab, 'b').get('visitors')) == bool(system))  # fmt: skip


# ------------------------------------------------------------------------------
def stays(lab, label, system=''):
    """Nothing happens by itself."""
    time.sleep(SETTLED)
    lab.check(f'{label} alice stays in {system or "a.test"}', in_service(lab, 'alice', system)
              and not lab.status('alice').get('migration_error'))  # fmt: skip


# ------------------------------------------------------------------------------
def during_call(lab):
    """A change of the network waits for the end of the call."""
    lab.command('alice', 'call')
    lab.wait('IMC-02 alice calls her group', lambda: lab.status('alice').get('call_state') == 'active')
    lab.command('alice', f'network {THERE}')
    stays(lab, 'IMC-02 during the call:')
    lab.check('IMC-02 the call goes on', lab.status('alice').get('call_state') == 'active')
    lab.speech('IMC-02', 'alice', ['carol'])
    lab.command('alice', 'hangup')
    lab.wait('IMC-02 after the call: alice in service in b.test', lambda: in_service(lab, 'alice', 'b.test'), 60)
    moved(lab, 'IMC-02', HOME, '')


# ------------------------------------------------------------------------------
def manual(lab):
    """The user chooses among the systems for the network."""
    lab.command('alice', 'migration-choice manual')
    lab.wait('IMC-03 manual', lambda: choice(lab, 'mode') == 'manual')
    lab.command('alice', f'network {THERE}')
    stays(lab, 'IMC-03')
    lab.check('IMC-03 the list has system b', choice(lab, 'systems') == ['b.test'])
    lab.command('alice', f'network {NOBODYS}')
    lab.wait('IMC-03 no system for another network', lambda: choice(lab, 'systems') == [])
    lab.command('alice', f'network {THERE}')
    lab.command('alice', 'migrate b.test')
    lab.wait('IMC-03 alice migrates when she says so', lambda: in_service(lab, 'alice', 'b.test'), 60)
    lab.check('IMC-03 the choice goes with her', choice(lab, 'mode') == 'manual')
    lab.command('alice', f'network {HOME}')
    stays(lab, 'IMC-03 her own network:', 'b.test')
    lab.command('alice', 'return')
    lab.wait('IMC-03 and returns when she says so', lambda: in_service(lab, 'alice', ''), 60)
    lab.command('alice', 'migration-choice auto')
    lab.wait('IMC-03 automatic again', lambda: choice(lab, 'mode') == 'auto')


# ------------------------------------------------------------------------------
def second_profile(lab):
    """Only the user profile of index 2 names system b (TS 24.484 clause 4.2.2.1.2.3); carol may write alice's documents."""
    system, role = USERS['carol']
    path = f'/org.3gpp.mcptt.user-profile/users/{lab.ids["alice"]}/mcptt-user-profile-'
    root = lab.config('alice')['endpoints']['cms'].rstrip('/')
    first, second = (f'{root}{path}{index}.xml' for index in (1, 2))
    send = lambda *requests: xcap(lab.compose(system), role, [  # noqa: E731
        dict(method=method, url=url, body=body, headers=headers) for method, url, body, headers in requests])
    kept = send(('GET', first, None, {}))[0]
    mime = {'Content-Type': kept['headers']['content-type']}
    text = kept['body']
    start, end = '<MigratablePartnerMCPTTSystemInfo', '</MigratablePartnerMCPTTSystemInfo>'
    lab.check('IMC-05 the profile of alice names system b', text.count(end) == 1)
    without = text[:text.index(start)] + text[text.index(end) + len(end):]
    answers = send(('PUT', second, text.replace('user-profile-index="1"', 'user-profile-index="2"'), mime), ('PUT', first, without, mime))
    lab.check(f'IMC-05 now only the second one does ({[answer["status"] for answer in answers]})',
              all(answer['status'] in (200, 201) for answer in answers))  # fmt: skip
    lab.wait('IMC-05 which alice\'s client knows', lambda: lab.status('alice').get('migratable_systems') == [], 30)
    # System a's server permits a migration only by the profile of the index in the request.
    moved(lab, 'IMC-05', THERE, 'b.test')
    moved(lab, 'IMC-05', HOME, '')


# ------------------------------------------------------------------------------
def body(lab):
    """The scenario."""
    lab.ready()
    lab.wait('the user profile of alice names b.test',
             lambda: lab.status('alice').get('migratable_systems') == ['b.test'])  # fmt: skip
    lab.check('the choice is automatic', choice(lab, 'mode') == 'auto')
    moved(lab, 'IMC-01', THERE, 'b.test')
    moved(lab, 'IMC-01', HOME, '')
    during_call(lab)
    manual(lab)
    lab.command('alice', f'network {NOBODYS}')
    stays(lab, 'IMC-04 a network no system has:')
    moved(lab, 'IMC-04', THERE, 'b.test')
    lab.command('alice', f'network {NOBODYS}')
    stays(lab, 'IMC-04 a network no system has:', 'b.test')
    moved(lab, 'IMC-04', HOME, '')
    second_profile(lab)


if __name__ == '__main__':
    InterconnectLab('interconnect-network', __doc__).run(body)
