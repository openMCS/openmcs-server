#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Two interconnected MCPTT systems on one host (TS 23.280 clause 10.14, TS 24.379 clause 7A).

  tools/interconnect-lab.py prepare --directory DIR --project NAME [prepare-prearranged-test.py options...]
  tools/interconnect-lab.py up|down --directory DIR
  tools/interconnect-lab.py smoke --directory DIR      each system's own scenario, in both at the same time
  tools/interconnect-lab.py reach --directory DIR      each MCPTT server reaches the other over mutual TLS
  tools/interconnect-lab.py run --directory DIR SCENARIO...   tests/integration/SCENARIO.py on the running lab

prepare makes two labs of tools/prepare-prearranged-test.py, DIR/a (domain a.test: alice, carol, erin, grace) and
DIR/b (domain b.test: bob, dave, frank, heidi), each with its own SIP core, servers, common services, KMS and CA, in
its own Compose project (NAME-a, NAME-b) and network. The services of SHARED are also on the network
NAME-interconnect, under the names <service>.<domain>; nothing else of one system can be reached from the other.
A container on both networks finds a bare service name on its own system's network first (gw_priority). The GMS and
the KMS are known by their full names (gms.<domain>, kms.<domain>): their URIs are key identities (TS 33.180), so the
two systems' must differ. up gives each KMS the other's certificate before the other services start.

The options after prepare's own go to both labs, for example --images TAG --client-image IMAGE --private-call.
"""

import argparse
import json
import secrets
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / '.cache/deps/docker-compose-linux-x86_64'
SYSTEMS = {
    'a': dict(domain='a.test', users=['alice', 'carol', 'erin', 'grace']),
    'b': dict(domain='b.test', users=['bob', 'dave', 'frank', 'heidi']),
}
ROLES = ['client-a', 'client-b', 'client-c', 'client-d']
# The services a partner system reaches. The CRL point: a certificate's CRL is fetched by whoever checks it.
SHARED = ['mcptt-server', 'gms', 'idms', 'crl']


# ------------------------------------------------------------------------------
def load(path):
    """A JSON file."""
    return json.loads(path.read_text())


# ------------------------------------------------------------------------------
def save(path, value):
    """Write a JSON file, as the other lab tools do."""
    path.write_text(json.dumps(value, indent=2) + '\n')


# ------------------------------------------------------------------------------
def lab_input(system):
    """The lab.json of one system: config/lab.json with its domain, users, CA name and CRL host."""
    source = load(ROOT / 'config/lab.json')
    domain, users = system['domain'], system['users']
    source.update(domain=domain, ca_name=f'OpenMCS lab CA of {domain}', crl_host=f'crl.{domain}')
    for user, name, other in zip(source['users'], users[:2], reversed(users[:2]), strict=True):
        user.update(username=name, mcptt_user=f'{name}.mcptt')
        user['private_call']['targets'] = [f'{other}.mcptt']
    return source


# ------------------------------------------------------------------------------
def full_names(directory):
    """Name each system's GMS and KMS by their full names, everywhere in its configuration."""
    for key, system in SYSTEMS.items():
        for path in [directory / key / 'compose.json', *(directory / key / 'generated').glob('*.json')]:
            text = path.read_text()
            for name in ('gms', 'kms'):
                text = text.replace(f'https://{name}:', f'https://{name}.{system["domain"]}:')
            path.write_text(text)


# ------------------------------------------------------------------------------
def shared_group(directory):
    """Two groups in each system, prearranged shared@<domain> and chat shared-chat@<domain>, of the first two users of
    both systems, protected and with priority calls as the system's own first group."""
    ids = {
        key: [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for role in ROLES[:2]]
        for key in SYSTEMS
    }
    for key, system in SYSTEMS.items():
        path = directory / key / 'generated/site.json'
        site = load(path)
        members, own = ids['a'] + ids['b'], site['groups'][0]
        for name, kind in (('shared', {}), ('shared-chat', dict(type='chat'))):
            group = dict(id=f'sip:{name}@{system["domain"]}', members=members, **kind)
            group.update({field: own[field] for field in ('protect_media', 'protect_floor')})
            if 'priority_policy' in own:
                group['priority_policy'] = {
                    field: members if field.endswith('_users') else value
                    for field, value in own['priority_policy'].items()
                }
            site['groups'].append(group)
        for user in site['users']:
            if user['mcptt_id'] in ids[key]:
                user['groups'] += [f'sip:{name}@{one["domain"]}' for one in SYSTEMS.values()
                                   for name in ('shared', 'shared-chat')]  # fmt: skip
        save(path, site)


# ------------------------------------------------------------------------------
def partner_targets(directory):
    """The partner in the common services' configuration (docs/DEVELOPER_GUIDE.md, "Interconnection"). A user whose
    private calls are limited to named users may also call the partner's four users."""
    secret = secrets.token_hex(32)
    ids = {
        key: [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for role in ROLES] for key in SYSTEMS
    }
    for key, other in (('a', 'b'), ('b', 'a')):
        path = directory / key / 'generated/site.json'
        site = load(path)
        domain = SYSTEMS[other]['domain']
        site['gms_service_uri'] = f'sip:gms@{SYSTEMS[key]["domain"]}'
        partner = dict(domain=domain, gms=f'https://gms.{domain}:8443', gms_service_uri=f'sip:gms@{domain}',
                       secret=secret, ca_file='/config/tls/ca-partners.crt')  # fmt: skip
        if site['groups'][0]['protect_media']:
            partner['kms'] = f'https://kms.{domain}:8443'
        site['partner_systems'] = [partner]
        for user in site['users']:
            if (user.get('private_call') or {}).get('targets'):
                user['private_call']['targets'] += ids[other]
        save(path, site)


# ------------------------------------------------------------------------------
def interconnect(directory, key, network, spk):
    """Put the shared services of one system on the common network and make its MCPTT server and GMS trust the partner's
    CA. spk: the SPK of the two MCPTT servers (TS 33.180 clause 5.5), or None."""
    lab, domain = directory / key, SYSTEMS[key]['domain']
    path = lab / 'compose.json'
    compose = load(path)
    compose['networks']['interconnect'] = dict(name=network, external=True)
    for name in SHARED:
        alias = dict(aliases=[f'{name}.{domain}'])
        compose['services'][name]['networks'] = {'mcx': dict(alias, gw_priority=1), 'interconnect': alias}
    compose['services']['kms']['networks'] = {'mcx': dict(aliases=[f'kms.{domain}'])}
    # TS 33.180 clause 6.1.1 (TS 33.310): the CAs of both systems.
    tls = lab / 'generated/tls'
    bundle = tls / 'ca-partners.crt'
    bundle.write_text(''.join((directory / name / 'generated/tls/ca.crt').read_text() for name in SYSTEMS))
    bundle.chmod(0o644)
    for name in ('mcptt-server', 'gms'):
        compose['services'][name]['volumes'].append(
            dict(type='bind', source=str(bundle), target='/config/tls/ca-partners.crt', read_only=True)
        )
    save(path, compose)
    config_path = lab / 'generated/mcptt-server.json'
    config = load(config_path)
    config['tls']['ca_file'] = '/config/tls/ca-partners.crt'
    # The name both networks have for the server: its own clients and SIP core, and the partner, reach it by it.
    config['sip']['advertise'] = config['media']['advertise'] = f'mcptt-server.{domain}'
    # docs/DEVELOPER_GUIDE.md, "Interconnection": the partner's MCPTT server, by the partner's domain.
    partner = SYSTEMS['b' if key == 'a' else 'a']['domain']
    entry = dict(host=f'mcptt-server.{partner}', service_uri=f'sip:mcptt@{partner}')
    if spk:
        entry.update(spk=spk, kms_uri=f'https://kms.{partner}:8443')
    config['mcptt']['interconnection'] = dict(partners={partner: entry})
    save(config_path, config)


# ------------------------------------------------------------------------------
def prepare(directory, project, options):
    """Make both labs and connect them."""
    if directory.exists():
        raise SystemExit(f'refusing to overwrite existing fixture {directory}')
    directory.mkdir(parents=True, mode=0o700)
    for key, system in SYSTEMS.items():
        save(directory / f'{key}.lab.json', lab_input(system))
        subprocess.run(
            [sys.executable, str(ROOT / 'tools/prepare-prearranged-test.py'), '--directory', str(directory / key),
             '--input', str(directory / f'{key}.lab.json'), '--project', f'{project}-{key}',
             '--username', f'client-c={system["users"][2]}', '--username', f'client-d={system["users"][3]}', *options],
            check=True)  # fmt: skip
        speech = directory / key / 'artifacts/speech'
        speech.mkdir(parents=True, exist_ok=True)
        for wav in (ROOT / 'artifacts/speech').glob('*.wav'):
            shutil.copy(wav, speech)
    full_names(directory)
    shared_group(directory)
    partner_targets(directory)
    spk = None
    if '--protected' in options:
        spk = dict(id=0x30000000 | secrets.randbits(28), key=secrets.token_hex(16), rand=secrets.token_hex(16))
    network = f'{project}-interconnect'
    for key in SYSTEMS:
        interconnect(directory, key, network, spk)
        subprocess.run([*compose_command(directory, project, key), 'config', '--quiet'], check=True)
    save(directory / 'interconnect.json', dict(project=project, network=network))


# ------------------------------------------------------------------------------
def compose_command(directory, project, key):
    """The Compose command of one system."""
    return [str(COMPOSE), '-p', f'{project}-{key}', '-f', str(directory / key / 'compose.json')]


# ------------------------------------------------------------------------------
def both(command_of, label):
    """Run one command per system at the same time, each with its output in one piece; exit when one fails."""
    running = {
        key: subprocess.Popen(command_of(key), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for key in SYSTEMS
    }
    failed = []
    for key, process in running.items():
        output = process.communicate()[0]
        print(f'{key}: {label} {"failed" if process.returncode else "done"}', flush=True)
        if process.returncode:
            print(output, flush=True)
            failed.append(key)
    if failed:
        raise SystemExit(f'{label} failed in {", ".join(failed)}')


# ------------------------------------------------------------------------------
def exchange_kms_certificates(directory, lab):
    """TS 33.180 clause 5.2.8.3: each KMS's certificate (its public parameters) loaded onto the other KMS."""
    both(lambda key: [*compose_command(directory, lab['project'], key), 'up', '-d', '--wait', 'kms'], 'KMS start')
    certificates = {}
    for key in SYSTEMS:
        read = subprocess.run(
            [*compose_command(directory, lab['project'], key), 'exec', '-T', 'kms', 'cat', '/data/kms-authority.json'],
            check=True, capture_output=True, text=True)  # fmt: skip
        certificates[key] = json.loads(read.stdout)['public_parameters']
    for key, other in (('a', 'b'), ('b', 'a')):
        path = directory / key / 'generated/site.json'
        site = load(path)
        site['security']['external_kms_certificates'] = [certificates[other]]
        save(path, site)
    both(lambda key: [*compose_command(directory, lab['project'], key), 'restart', 'kms'], 'KMS restart')


# ------------------------------------------------------------------------------
def up(directory, lab):
    """Start both systems."""
    if subprocess.run(['docker', 'network', 'inspect', lab['network']], capture_output=True).returncode:
        subprocess.run(['docker', 'network', 'create', lab['network']], check=True, stdout=subprocess.DEVNULL)
    if 'kms' in load(directory / 'a/generated/site.json')['partner_systems'][0]:
        exchange_kms_certificates(directory, lab)
    both(lambda key: [*compose_command(directory, lab['project'], key), 'up', '-d', '--wait'], 'start')


# ------------------------------------------------------------------------------
def down(directory, lab):
    """Remove both systems with their volumes, and the common network."""
    both(lambda key: [*compose_command(directory, lab['project'], key), 'down', '-v', '--remove-orphans'], 'removal')
    subprocess.run(['docker', 'network', 'rm', lab['network']], capture_output=True)


# ------------------------------------------------------------------------------
def smoke(directory, lab):
    """Each system's prearranged group call scenario, in both systems at the same time."""
    both(lambda key: [sys.executable, str(ROOT / 'tests/integration/prearranged_scenario.py'),
                      '--compose', str(directory / key / 'compose.json'),
                      '--artifacts', str(directory / key / 'artifacts'),
                      '--project', f'{lab["project"]}-{key}'], 'prearranged_scenario')  # fmt: skip


# ------------------------------------------------------------------------------
def reach(directory, lab):
    """Each MCPTT server opens a mutual TLS connection to the other's SIP port, and none to a service not shared."""
    for key, other in (('a', 'b'), ('b', 'a')):
        domain = SYSTEMS[other]['domain']
        execute = [*compose_command(directory, lab['project'], key), 'exec', '-T', 'mcptt-server']
        # curl speaks no SIP: a completed handshake is the point (exit status 0, or an error after the connection).
        result = subprocess.run(
            [*execute, 'curl', '--silent', '--show-error', '--verbose', '--max-time', '5', '--output', '/dev/null',
             '--cacert', '/config/tls/ca-partners.crt', '--cert', '/config/tls/mcptt-server.crt',
             '--key', '/config/tls/mcptt-server.key', f'https://mcptt-server.{domain}:5061/'],
            capture_output=True, text=True)  # fmt: skip
        if 'SSL certificate verify ok' not in result.stderr and 'SSL certificate verified' not in result.stderr:
            raise SystemExit(f'{key}: no TLS connection to mcptt-server.{domain}:\n{result.stderr}')
        hidden = subprocess.run([*execute, 'getent', 'hosts', f'sip-core.{domain}'], capture_output=True)
        if hidden.returncode == 0:
            raise SystemExit(f'{key}: sip-core.{domain} is reachable')
        print(f'{key}: mcptt-server.{domain} reached over mutual TLS; sip-core.{domain} is not reachable')


# ------------------------------------------------------------------------------
def run(directory, lab, scenarios):
    """Scenarios that use both systems (tests/integration/interconnect_lab.py)."""
    for scenario in scenarios:
        subprocess.run(
            [sys.executable, str(ROOT / f'tests/integration/{scenario}.py'), '--directory', str(directory)],
            check=True)  # fmt: skip


# ------------------------------------------------------------------------------
def main():
    """Run one command."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['prepare', 'up', 'down', 'smoke', 'reach', 'run'])
    parser.add_argument('--directory', type=Path, default=ROOT / 'artifacts/interconnect-lab')
    parser.add_argument('--project', default='openmcx-interconnect', help='prepare only')
    args, options = parser.parse_known_args()
    directory = args.directory.resolve()
    if args.command == 'prepare':
        prepare(directory, args.project, options)
        return
    if args.command == 'run':
        run(directory, load(directory / 'interconnect.json'), options)
        return
    if options:
        parser.error(f'unknown options {" ".join(options)}')
    commands = dict(up=up, down=down, smoke=smoke, reach=reach)
    commands[args.command](directory, load(directory / 'interconnect.json'))


if __name__ == '__main__':
    main()
