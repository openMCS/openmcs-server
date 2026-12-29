#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The gateway servers between two interconnected systems (tools/interconnect-lab.py prepare --gateways ...
--private-call): who may reach a gateway, the local policy of each side, and the topology hiding. What a gateway carries
is read from the wire in a lab made with --disable-tls; with TLS that part checks the addresses only.

Specifications: TS 24.379 V19.7.0 clause 6.8, TS 33.180 V19.4.0 clause 11.1.3 (Rel-19).
"""

import base64
import json
import re
import subprocess

from interconnect_lab import ROOT, InterconnectLab
from interconnect_private_scenario import active, raw_message

# Host names of a system that only its own servers use.
HOSTS = ['sip-core', 'mcptt-server', 'mcptt-gateway:', 'mcptt-gateway.', 'mcvideo-server', 'mcvideo-gateway:',
         'mcvideo-gateway.', 'mcdata-server', 'mcdata-gateway:', 'mcdata-gateway.', 'content-server', 'http-proxy', 'mcx-user-db']  # fmt: skip
# Names so short that they turn up in base64 text by chance: these count only as a whole host name.
SHORT_HOSTS = ['idms', 'cms']


# ------------------------------------------------------------------------------
def leaked(names, text):
    """The names found in the text, each with what surrounds it."""
    patterns = [re.escape(name) for name in names] + [rf'(?<![\w+-]){name}(?![\w+-])' for name in SHORT_HOSTS]
    found = (re.search(pattern, text) for pattern in patterns)
    return [text[max(0, match.start() - 40) : match.end() + 40] for match in found if match]


# ------------------------------------------------------------------------------
class Capture:
    """The packets of a system's gateway server, on both its networks (topology_probe.py)."""

    def __init__(self, lab, system):
        self.lab, self.system = lab, system
        self.container = self.identifier(f'{lab.service}-gateway')
        self.process = subprocess.Popen(
            ['docker', 'run', '--rm', '-i', '--network', f'container:{self.container}', '--user', '0',
             '-v', f'{ROOT / "tests/integration"}:/probe:ro', 'openmcx-dev:0.7', 'python3', '/probe/topology_probe.py'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)  # fmt: skip
        if self.process.stdout.readline().strip() != 'capturing':
            raise RuntimeError('the capture did not start')

    # ------------------------------------------------------------------------------
    def identifier(self, service):
        """The container of a service of the system."""
        return subprocess.run(self.lab.compose(self.system) + ['ps', '-q', service], capture_output=True, text=True,
                              check=True).stdout.strip()  # fmt: skip

    # ------------------------------------------------------------------------------
    def end(self):
        """(internal, external): for each side the addresses and the payload, as one text."""
        output = self.process.communicate(timeout=60)[0]
        found = json.loads(output.splitlines()[-1])
        common = self.network(self.lab.lab['network'])
        sides = {True: (set(), []), False: (set(), [])}
        for seen in found.values():
            addresses, texts = sides[bool(common & set(seen['addresses']))]
            addresses.update(seen['addresses'])
            texts += [base64.b64decode(stream).decode('latin-1') for stream in seen['streams']]
        return [(addresses, '\n'.join(texts)) for addresses, texts in (sides[False], sides[True])]

    # ------------------------------------------------------------------------------
    @staticmethod
    def network(name):
        """The addresses of the containers on a network."""
        run = subprocess.run(['docker', 'network', 'inspect', name], capture_output=True, text=True, check=True)
        return {entry['IPv4Address'].split('/')[0] for entry in json.loads(run.stdout)[0]['Containers'].values()}

    # ------------------------------------------------------------------------------
    def inside(self):
        """The addresses of both systems' own networks."""
        project = self.lab.lab['project']
        return set().union(*(self.network(f'{project}-{key}_mcx') for key in ('a', 'b')))


# ------------------------------------------------------------------------------
def policy(lab, system, **changes):
    """Change the policy a system's gateway has for its partner, and start it again."""
    name = f'{lab.service}-gateway'
    path = lab.directory / system / f'generated/{name}.json'
    config = json.loads(path.read_text())
    (partner,) = config['gateway']['partners'].values()
    for field, value in changes.items():
        partner.pop(field, None)
        if value is not None:
            partner[field] = value
    path.write_text(json.dumps(config, indent=2) + '\n')
    subprocess.run(lab.compose(system) + ['restart', name], check=True, capture_output=True)
    subprocess.run(lab.compose(system) + ['up', '-d', '--wait', '--no-deps', '--no-recreate', name],
                   check=True, capture_output=True)  # fmt: skip


# ------------------------------------------------------------------------------
def call(lab, name):
    """A private call from alice to bob and one from bob to alice, each with speech."""
    for caller, callee, system in (('alice', 'bob', 'a'), ('bob', 'alice', 'b')):
        lab.command(caller, f'private {lab.ids[callee]} auto')
        lab.wait(f'{name} {caller} calls {callee}',
                 lambda one=caller, other=callee, key=system: active(lab, one, other, key))  # fmt: skip
        lab.speech(name, caller, [callee])
        lab.command(caller, 'hangup')
        lab.wait(f'{name} released', lab.idle)


# ------------------------------------------------------------------------------
def refused(lab, label, code, warning):
    """A private call of alice to bob is refused so."""
    lab.command('alice', f'private {lab.ids["bob"]} auto')
    lab.wait(f'{label}: {code} with warning {warning}', lab.rejected('alice', code, warning))


# ------------------------------------------------------------------------------
def checks(lab, prefix, call, refused, further=()):
    """The checks of a service's gateways in order: call makes its private calls both ways, refused a refused one. further:
    more identifiers that differ on the two sides, and the pattern of each."""
    clear = '--disable-tls' in json.loads((lab.directory / 'a/compose.json').read_text())['services'][
        f'{lab.service}-gateway']['command']  # fmt: skip

    captures = {system: Capture(lab, system) for system in ('a', 'b')}
    call(lab, f'{prefix}-01')
    inside = captures['a'].inside()
    for system, capture in captures.items():
        (own, internal), (common, external) = capture.end()
        lab.check(f'{prefix}-02 {system}: no address of the systems on the common network', not common & inside)
        lab.check(f'{prefix}-02 {system}: no address of the common network inside', not own & (common - inside))
        lab.check(f'{prefix}-02 {system}: traffic on both networks', bool(internal) and bool(external))
        if not clear:
            continue
        identifiers = {
            what: [set(re.findall(pattern, text)) for text in (internal, external)]
            for what, pattern in (('Call-ID', r'(?m)^Call-ID: (\S+)'), ('session identity', r';mc(?:ptt|data)-session=([\w-]+)'),
                                  ('tag', r';tag=(\w+)'), ('branch', r';branch=([\w.-]+)'), *further)}  # fmt: skip
        for what, (here, there) in identifiers.items():
            lab.check(f'{prefix}-03 {system}: no {what} in common ({len(here)}, {len(there)})',
                      here and there and not here & there)  # fmt: skip
        leaks = leaked([*inside, *HOSTS], external)
        lab.check(f'{prefix}-03 {system}: no internal address or host name in what is sent ({leaks})', not leaks)
        psi = [name for name in (f'sip:{lab.service}@', 'sip:partner-') if name in external]
        lab.check(f'{prefix}-03 {system}: no URI of the servers ({psi})', not psi)

    asserted = lab.edge['uri'] + 'a.test'
    if not clear:
        status = raw_message(lab, 'server', asserted, lab.ids['alice'], lab.ids['bob'], certificate='http-exchange')
        lab.check(f'{prefix}-04 the address of the partner with another certificate of its CA is refused ({status})',
                  status == 403)  # fmt: skip

    policy(lab, 'a', outgoing=False)
    refused(lab, f'{prefix}-05 local policy at the exit', 403, '179 service not authorized with the interconnected system')
    policy(lab, 'a', outgoing=None)
    policy(lab, 'b', incoming=dict(session_types=['prearranged', 'chat']))
    refused(lab, f'{prefix}-06 local policy at the entry', 403, '180 service not authorized by the interconnected system')
    policy(lab, 'b', incoming=None)
    call(lab, f'{prefix}-07')


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    for user in ('alice', 'bob'):
        lab.command(user, 'answer-mode auto')
    checks(lab, 'IGW', call, refused)


if __name__ == '__main__':
    InterconnectLab('interconnect-gateway', __doc__).run(body)
