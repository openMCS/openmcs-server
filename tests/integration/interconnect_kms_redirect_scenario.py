#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The KMS of a partner's user learnt from the partner (tools/interconnect-lab.py prepare ... --private-call --mcvideo
--pre-established --protected --partner-kms-unknown).

System a's servers do not know the KMS of system b's users. alice keys a private call to bob with her own KMS; bob's
system refuses it with a KMS Redirect Response, which hers passes on, and she keys it again with the KMS named there
(TS 24.379 clauses 11.1.1.2.1.3, 11.1.1.3.2 and 11.1.1.4.1; TS 24.281 clause 10.2; TS 33.180 clause 5.2.8.4).

Specifications: TS 24.379 V19.7.0, TS 24.281 V19.7.0, TS 33.180 V19.4.0 (Rel-19).
"""

import json
import subprocess

import interconnect_private_scenario as speech
import interconnect_video_private_scenario as video
from interconnect_video_pre_established_scenario import viewing
from interconnect_lab import InterconnectLab, InterconnectVideoLab


# ------------------------------------------------------------------------------
def events(lab, system, name):
    """The events of this name of a system's server of the service, in order."""
    run = subprocess.run(lab.compose(system) + ['logs', '--no-color', '--no-log-prefix', f'{lab.service}-server'],
                         capture_output=True, text=True, check=True)  # fmt: skip
    return [json.loads(line) for line in run.stdout.splitlines() if f'"event":"{name}"' in line]


# ------------------------------------------------------------------------------
def redirects(lab, system):
    """The targets for which a system's server has sent a KMS Redirect Response of its own."""
    return [event['target'] for event in events(lab, system, 'kms_redirect_sent')]


# ------------------------------------------------------------------------------
def redirected(lab, label, call, over_session=False):
    """The call takes one redirect, of the called user's system, which the caller follows."""
    before, accepted = redirects(lab, 'b'), len(events(lab, 'a', 'pre_session_refer_accepted'))
    call()
    lab.check(f'{label} over a pre-established session: {over_session}',
              (len(events(lab, 'a', 'pre_session_refer_accepted')) > accepted) == over_session)  # fmt: skip
    told = lab.status('alice').get('last_krr' if lab.service == 'mcptt' else 'mcvideo_last_krr') or {}
    lab.check(f'{label} system b told alice once which KMS bob has', redirects(lab, 'b') == [*before, lab.ids['bob']])
    lab.check(f'{label} system a, which does not know it, told nothing', not redirects(lab, 'a'))
    chosen = told.get('chosen') or told.get('selected_receiver_kms') or ''
    lab.check(f'{label} alice followed it', chosen == 'https://kms.b.test:8443')


# ------------------------------------------------------------------------------
def spoken(lab, label):
    """alice calls bob, and both hear each other."""
    lab.command('alice', f'private {lab.ids["bob"]} auto')
    lab.wait(f'{label} active at both', lambda: speech.active(lab, 'alice', 'bob', 'a'))
    lab.speech(label, 'alice', ['bob'])
    lab.speech(label, 'bob', ['alice'], 'bravo.wav')
    lab.command('alice', 'hangup')
    lab.wait(f'{label} released', lab.idle)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    calls = InterconnectLab(lab.name, __doc__)
    calls.checks = lab.checks
    calls.ready()
    for user in ('alice', 'bob'):
        lab.command(user, 'answer-mode auto')
    place = ' through gateways' if lab.lab['gateways'] else ''
    redirected(calls, f'IKR-01{place}', lambda: spoken(calls, 'IKR-01'))
    redirected(lab, f'IKR-02{place}', lambda: video.private(lab, 'IKR-02', 'alice', 'bob', 'auto'))
    lab.command('alice', 'pre-establish')
    lab.wait('IKR-03 alice has a pre-established session',
             lambda: (lab.status('alice').get('pre_session') or {}).get('state') == 'established')  # fmt: skip
    redirected(calls, f'IKR-03{place}', lambda: spoken(calls, 'IKR-03'), over_session=True)
    lab.command('alice', 'mcvideo-pre-establish')
    lab.wait('IKR-03 alice has one for MCVideo', lambda: (lab.video('alice', 'pre_session') or {}).get('state') == 'established')
    # Of the one-to-one calls of MCVideo only ambient viewing goes over it.
    redirected(lab, f'IKR-03 MCVideo{place}', lambda: viewing(lab, 'IKR-03 MCVideo', 'alice', 'bob', 'remote'),
               over_session=True)


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-kms-redirect', __doc__).run(body)
