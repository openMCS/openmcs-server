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
A container on both networks finds a bare service name on its own system's network first (gw_priority). The GMS, the
KMS and the IdMS are known by their full names (gms.<domain>, ...): their URIs are key identities (TS 33.180) and the
issuer of the tokens, so the two systems' must differ. up gives each KMS the other's certificate before the other services start.

With --gateways only the edges of the two systems meet: a gateway server of each service (mcptt-gateway, TS 24.379 clause 6.8) in
each, known to the other as sip-exchange.<domain>, and the HTTP proxy, known as http-exchange.<domain>. The servers and
the GMSs are then on their own system's network only, and trust their own system's CA only.

With --migration alice may migrate from system a to system b (TS 24.379 clause 7A), where the account of client-d
(heidi) is alice's; b has no client-d then. alice's client is on both systems' own networks, and knows the servers of b
as <service>.b.test.

With --mcvideo each system also has an MCVideo server (TS 24.281), on the common network as well, and all users and the
shared groups have MCVideo: the interconnect_video_* scenarios. With --migration too, alice migrates with it.

With --mcdata the MCData servers (TS 24.282) are on the common network as well, and the first two users of each system
have MCData in the shared groups and with the partner's users: the interconnect_data_* scenarios. With --migration too,
alice migrates with it.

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
PLMNS = {'a': '001-01', 'b': '001-02'}  # with --migration: the network of each system
ROLES = ['client-a', 'client-b', 'client-c', 'client-d']
# The services a partner system reaches. The CRL point: a certificate's CRL is fetched by whoever checks it.
SHARED = ['mcptt-server', 'gms', 'idms', 'crl']
# The MC service servers of a system that have partners: the service -> its server; the others with --mcvideo and --mcdata.
SERVERS = {'mcptt': 'mcptt-server', 'mcvideo': 'mcvideo-server', 'mcdata': 'mcdata-server'}
# With gateways: the service -> its name on the common network, where it has a certificate of that name.
EXCHANGES = {'mcptt-gateway': 'sip-exchange', 'mcvideo-gateway': 'video-exchange', 'mcdata-gateway': 'data-exchange',
             'http-proxy': 'http-exchange'}  # fmt: skip
GATEWAY_PORT = 5061
# What a migrated user's client reaches of the partner system.
ACCESS = ['sip-core', 'http-proxy', 'idms', 'kms', 'mcptt-server', 'crl']


# ------------------------------------------------------------------------------
def load(path):
    """A JSON file."""
    return json.loads(path.read_text())


# ------------------------------------------------------------------------------
def save(path, value):
    """Write a JSON file, as the other lab tools do."""
    path.write_text(json.dumps(value, indent=2) + '\n')


# ------------------------------------------------------------------------------
def lab_input(system, gateways):
    """The lab.json of one system: config/lab.json with its domain, users, CA name and CRL host."""
    source = load(ROOT / 'config/lab.json')
    if gateways:
        source['extra_roles'] = ['mcptt-gateway', 'mcvideo-gateway', 'mcdata-gateway', *EXCHANGES.values()]
    domain, users = system['domain'], system['users']
    source.update(domain=domain, ca_name=f'OpenMCS lab CA of {domain}', crl_host=f'crl.{domain}')
    for user, name, other in zip(source['users'], users[:2], reversed(users[:2]), strict=True):
        user.update(username=name, mcptt_user=f'{name}.mcptt')
        user['private_call']['targets'] = [f'{other}.mcptt']
    return source


# ------------------------------------------------------------------------------
def full_names(directory):
    """Name each system's GMS, KMS and IdMS by their full names, everywhere in its configuration."""
    for key, system in SYSTEMS.items():
        for path in [directory / key / 'compose.json', *(directory / key / 'generated').glob('*.json')]:
            text = path.read_text()
            for name in ('gms', 'kms', 'idms'):
                text = text.replace(f'https://{name}:', f'https://{name}.{system["domain"]}:')
            path.write_text(text)


# ------------------------------------------------------------------------------
def shared_group(directory):
    """Three groups in each system, prearranged shared@<domain>, chat shared-chat@<domain> and shared-talk@<domain>, in
    which two may talk at once, of the first two users of both systems, protected and with priority calls as the
    system's own first group."""
    ids = {
        key: [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for role in ROLES[:2]]
        for key in SYSTEMS
    }
    for key, system in SYSTEMS.items():
        path = directory / key / 'generated/site.json'
        site = load(path)
        members, own = ids['a'] + ids['b'], site['groups'][0]
        talkers = dict(max_talkers=2, audio_mixing_entity='UE', allowed=members)
        for name, kind in (('shared', {}), ('shared-chat', dict(type='chat')), ('shared-talk', dict(multi_talker=talkers))):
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
                                   for name in ('shared', 'shared-chat', 'shared-talk')]  # fmt: skip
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
                       secret=secret, ca_file='/config/tls/ca-partners.crt', mutual_aid='groups')  # fmt: skip
        if site['groups'][0]['protect_media']:
            partner['kms'] = f'https://kms.{domain}:8443'
        site['partner_systems'] = [partner]
        for user in site['users']:
            if (user.get('private_call') or {}).get('targets'):
                user['private_call']['targets'] += ids[other]
        save(path, site)


# ------------------------------------------------------------------------------
def service_rights(directory):
    """The first two users of each system may use the services aimed at another user, in both systems (TS 24.484 clause
    8.3.2.7): call-back, remotely initiated calls, transfer, ambient listening, first-to-answer calls, another user's
    affiliations and selected group, the remote floor request."""
    ids = [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for key in SYSTEMS for role in ROLES[:2]]
    allowed = ('first_to_answer', 'callback', 'callback_cancel', 'remote_init', 'transfer', 'transfer_any',
               'ambient_remote', 'ambient_local')  # fmt: skip
    for key in SYSTEMS:
        path = directory / key / 'generated/site.json'
        site = load(path)
        for user in site['users']:
            if user['mcptt_id'] in ids:
                user['private_call'].update(dict.fromkeys(allowed, True))
                user.setdefault('group_call', {})['remote_init'] = True
                user.update(request_affiliated_groups=True, affiliate_others=True, recommend_affiliation=True,
                            trigger_remote_floor_request=True, remote_group_selection=ids)  # fmt: skip
                user['private_call']['forward_manual'] = True
        # The third user of each system forwards private calls to the partner's or their own system's second user:
        # frank at once, erin after three seconds without an answer (<call-forwarding-on> and the like).
        third = load(directory / key / f'generated/{ROLES[2]}.json')['mcptt']['user_id']
        policy = next(user for user in site['users'] if user['mcptt_id'] == third)['private_call']
        policy.update(allow_forwarding=True, forwarding_on=True, incoming_from=ids)
        if key == 'b':
            policy.update(forwarding_condition='immediate', forwarding_target=ids[3])
        else:
            policy.update(forwarding_condition='no-answer', forwarding_target=ids[1], forward_no_answer_timeout_ms=3000)
        save(path, site)
        # A transferred user has two private calls for a moment (clause 11.1.8.2.2).
        path = directory / key / 'generated/mcptt-server.json'
        server = load(path)
        server['mcptt']['private_call']['max_calls'] = 2
        save(path, server)


# ------------------------------------------------------------------------------
def adhoc_rights(directory):
    """The first two users of each system have every right of ad hoc group calls and emergency alerts (TS 24.484 clause
    8.3.2.7). With protected media the calls are keyed by the preconfigured group adhoc-security@<domain> of the system
    controlling them, of all users of both (TS 24.379 clause 17.4.2.2 step 11, TS 33.180 clause 5.7)."""
    ids = {key: [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for role in ROLES] for key in SYSTEMS}
    groups = {key: f'sip:adhoc-security@{system["domain"]}' for key, system in SYSTEMS.items()}
    for key in SYSTEMS:
        path = directory / key / 'generated/site.json'
        site = load(path)
        for user in site['users']:
            if user['mcptt_id'] in ids[key][:2]:
                user['adhoc_call'].update(emergency=True, modify=True, alert=True, alert_cancel=True,
                                          alert_participants=True)  # fmt: skip
        if site['groups'][0]['protect_media']:
            # With --mcvideo the system has such a group already, of its own users.
            site['groups'] = [group for group in site['groups'] if group['id'] != groups[key]]
            site['groups'].append(dict(id=groups[key], members=ids['a'] + ids['b'], preconfigured_use_only=True,
                                       protect_media=True, protect_floor=True))  # fmt: skip
            for user in site['users']:
                user['groups'] = list(dict.fromkeys(user['groups'] + list(groups.values())))
            server_path = directory / key / 'generated/mcptt-server.json'
            server = load(server_path)
            server['mcptt']['adhoc_call']['security_groups'] = [groups[key]]
            save(server_path, server)
            for role in ROLES:
                client_path = directory / key / f'generated/{role}.json'
                client = load(client_path)
                client['mcptt']['adhoc_security_groups'] = list(groups.values())
                save(client_path, client)
        save(path, site)


# ------------------------------------------------------------------------------
def regroup_rights(directory):
    """Regroups (TS 24.379 clause 16): in each system the preconfigured groups regroup-preconf@<domain> and
    regroup-chat@<domain> of all users of both systems. The first user of each system may regroup, and form temporary
    groups (TS 24.481 clause 6.3.14)."""
    ids = [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for key in SYSTEMS for role in ROLES]
    names = {'regroup-preconf': {}, 'regroup-chat': dict(type='chat')}
    for key, system in SYSTEMS.items():
        path = directory / key / 'generated/site.json'
        site = load(path)
        own = site['groups'][0]
        priority = {field: ids if field.endswith('_users') else value for field, value in own.get('priority_policy', {}).items()}
        for name, kind in names.items():
            site['groups'].append(dict(
                id=f'sip:{name}@{system["domain"]}', members=ids, preconfigured_use_only=True,
                call_policy=dict(max_participants=len(ids) + 1), **kind, **({'priority_policy': priority} if priority else {}),
                **{field: own[field] for field in ('protect_media', 'protect_floor')}))  # fmt: skip
        first = load(directory / key / f'generated/{ROLES[0]}.json')['mcptt']['user_id']
        for user in site['users']:
            user['regroup'] = user['mcptt_id'] == first
            if user['regroup']:
                user.setdefault('group_management', {})['temporary'] = True
            user['groups'] += [f'sip:{name}@{one["domain"]}' for one in SYSTEMS.values() for name in names]
        save(path, site)


# ------------------------------------------------------------------------------
def alias_rights(directory):
    """Functional aliases (TS 24.379 clause 9A) of each system for the first two users of both: "duty" (one activation,
    take-over allowed), "patrol" (two), and "closed", which the owning system gives its own users only although the other
    one lists it for its users too. A system lists a partner's alias with those of its own users who may activate it.
    The second user of each system may take an alias over and follow the users of one."""
    named = lambda key, role: load(directory / key / f'generated/{role}.json')['mcptt']['user_id']
    ids = {key: [named(key, role) for role in ROLES[:2]] for key in SYSTEMS}
    visitor = {'a': [], 'b': [named('b', ROLES[3])]}  # alice's account in system b (--migration) may have its "duty"
    for key in SYSTEMS:
        path = directory / key / 'generated/site.json'
        site = load(path)
        # Those of --mcdata's own scenarios stay (prepare-prearranged-test.py, add_mcdata_policy).
        site['functional_aliases'] = [alias for alias in site.get('functional_aliases', []) if 'mcdata_users' in alias]
        for owner, system in SYSTEMS.items():
            users = ids['a'] + ids['b'] if owner == key else ids[key]
            alias = lambda name: f'sip:{name}.alias@{system["domain"]}'
            site['functional_aliases'] += [
                dict(id=alias('duty'), users=users + (visitor[key] if owner == key else []), max_simultaneous_activations=1,
                     allow_takeover=True),  # fmt: skip
                dict(id=alias('patrol'), users=users, max_simultaneous_activations=2),
                dict(id=alias('closed'), users=ids[key], max_simultaneous_activations=1),
            ]
        for user in site['users']:
            if user['mcptt_id'] == ids[key][1]:
                user.update(functional_alias_takeover=True, functional_alias_query=True)
        save(path, site)


# ------------------------------------------------------------------------------
def video_rights(directory):
    """MCVideo as the functions above set up MCPTT (TS 24.281, TS 24.484 clause 9.3): the same users, by their MCVideo
    IDs, in the shared, ad hoc and regroup groups and in the functional aliases, and with the rights of calls to the
    partner's users. The multi-talker group shared-talk has no MCVideo part. The group shared-video@<domain> has all
    eight users: those of client-d accept each transmission by hand and are not queued."""
    clients = {key: [load(directory / key / f'generated/{role}.json') for role in ROLES] for key in SYSTEMS}
    video = {client['mcptt']['user_id']: client['mcvideo']['user_id'] for two in clients.values() for client in two}
    ids = {key: [client['mcvideo']['user_id'] for client in clients[key]] for key in SYSTEMS}
    first_two = ids['a'][:2] + ids['b'][:2]
    for key in SYSTEMS:
        path = directory / key / 'generated/site.json'
        site = load(path)
        policy = site['groups'][0]['mcvideo'].get('priority_policy', {})
        site['groups'].append(dict({field: site['groups'][0][field] for field in ('protect_media', 'protect_floor')},
                                   id=f'sip:shared-video@{SYSTEMS[key]["domain"]}', members=list(video)))  # fmt: skip
        for group in site['groups']:
            name = group['id'].removeprefix('sip:').split('@')[0]
            if name not in ('shared', 'shared-chat', 'shared-video', 'adhoc-security', 'regroup-preconf', 'regroup-chat'):
                continue
            members = [video[member] for member in group['members']]
            group['mcvideo'] = dict(members=members)
            if policy:
                group['mcvideo']['priority_policy'] = {
                    field: members if field.endswith('_users') else value for field, value in policy.items()
                }
            if group.get('preconfigured_use_only'):
                group['mcvideo']['preconfigured_use_only'] = True
        for alias in site['functional_aliases']:
            alias['mcvideo_users'] = [video[user] for user in alias['users']]
        other = ids['b' if key == 'a' else 'a']
        for user in site['users']:
            rights, own = user['mcvideo'], user['mcvideo_id']
            # The partner's groups, which this system's configuration has no members of.
            there = '@' + SYSTEMS['b' if key == 'a' else 'a']['domain']
            user['mcvideo_groups'] = [group for group in dict.fromkeys(user['groups']) if group.endswith(there)
                                      and 'shared-talk' not in group] + ['sip:shared-video' + there]  # fmt: skip
            if rights['private_call'].get('targets'):
                rights['private_call']['targets'] += other
            if own not in first_two:
                continue
            rights['private_call'].update(dict.fromkeys(('ambient_remote', 'ambient_local'), True))
            rights['adhoc_call'].update(emergency=True, modify=True, alert=True, alert_cancel=True,
                                        alert_participants=True)  # fmt: skip
            rights.update(request_affiliated_groups=True, affiliate_others=True, remote_group_selection=first_two,
                          regroup=own == ids[key][0])  # fmt: skip
            if own == ids[key][1]:
                rights.update(functional_alias_takeover=True, functional_alias_query=True)
        server_path = directory / key / 'generated/mcvideo-server.json'
        server = load(server_path)
        limit = server['mcvideo']['adhoc_call']['max_participants'] = 8
        if 'adhoc_group_call' in site.get('service_config', {}).get('mcvideo', {}):
            site['service_config']['mcvideo']['adhoc_group_call']['max_participants'] = limit
        save(server_path, server)
        save(path, site)


# ------------------------------------------------------------------------------
def large_files(directory):
    """A file may have 8 MiB (<max-data-size-fd-bytes>) in both systems."""
    for key in SYSTEMS:
        for name, section in (('site', 'mcdata_service'), ('mcdata-server', 'mcdata')):
            path = directory / key / f'generated/{name}.json'
            config = load(path)
            config[section]['max_data_size_fd_bytes'] = 8 * 1024 * 1024
            if name == 'mcdata-server':
                config[section]['media'] |= dict(session_ms=120000, idle_ms=120000)  # one such file, slowed down too
            save(path, config)


# ------------------------------------------------------------------------------
def data_rights(directory):
    """MCData between the systems (TS 24.282, TS 24.484 clause 10.3): the first two users of each system, by their MCData
    IDs, are the MCData members of the shared groups and may send to the partner's users and hear from them, but for the
    partner's third user, whom the second one refuses. What
    --mcdata gives a system's own users and groups stays as its own scenarios expect it: the first user of each may send
    300 bytes one-to-one, the second any size."""
    ids = {
        key: [load(directory / key / f'generated/{role}.json')['mcdata']['user_id'] for role in ROLES] for key in SYSTEMS
    }
    members, everyone = ids['a'][:2] + ids['b'][:2], ids['a'] + ids['b']
    for key in SYSTEMS:
        path = directory / key / 'generated/site.json'
        site = load(path)
        # The participants of an ad hoc group before a change and those it adds are counted (clause 24.4.5.1.1 step 4 a) i)).
        server_path = directory / key / 'generated/mcdata-server.json'
        server = load(server_path)
        server['mcdata']['adhoc']['max_participants'] = 8
        save(server_path, server)
        if 'adhoc_group_data_comn' in site.get('service_config', {}).get('mcdata', {}):
            site['service_config']['mcdata']['adhoc_group_data_comn']['max_participants'] = 8
        for group in site['groups']:
            if group['id'].removeprefix('sip:').split('@')[0] == 'shared':
                group['mcdata'] = dict(
                    members=members, sds_supported=True, allow_sds=True, transmit_all=True, fd_supported=True,
                    allow_fd=True, allow_emergency_alert=True, allow_emergency_call=True, allow_imminent_peril=True,
                    allow_enhanced_status=True, enhanced_status_values=[dict(id='1', value='On scene')])  # fmt: skip
            elif group['id'].removeprefix('sip:').split('@')[0] in ('adhoc-security', 'regroup-preconf'):
                # The groups whose keys protect the payloads of ad hoc group communications and regroups: of every user.
                group['mcdata'] = dict(members=everyone, sds_supported=True, allow_sds=True, transmit_all=True,
                                       fd_supported=True, allow_fd=True)  # fmt: skip
        # A group of the same members in which only the system's own second user may transmit.
        shared = next(group for group in site['groups'] if group['id'] == f'sip:shared@{SYSTEMS[key]["domain"]}')
        site['groups'].append(dict(
            id=f'sip:shared-listen@{SYSTEMS[key]["domain"]}', members=shared['members'],
            protect_media=shared['protect_media'], protect_floor=shared['protect_floor'],
            mcdata=dict(members=members, sds_supported=True, allow_sds=True, transmit_members=[ids[key][1]])))  # fmt: skip
        # The partner's media storage function (reference point MCData-FD-6, TS 23.282 clause 6.6.3.1.4).
        partner = site['partner_systems'][0]
        partner['content_server'] = f'https://content-server.{partner["domain"]}:8443'
        # The aliases of alias_rights, for the MCData IDs of the same users.
        by_mcptt = {user['mcptt_id']: user.get('mcdata_id') for user in site['users']}
        by_mcptt |= {load(directory / there / f'generated/{role}.json')['mcptt']['user_id']: mcdata_id
                     for there in SYSTEMS for role, mcdata_id in zip(ROLES, ids[there])}  # fmt: skip
        between = [alias for alias in site['functional_aliases'] if alias['id'].split('@')[0].endswith('.alias')]
        for alias in between:
            alias['mcdata_users'] = [by_mcptt[user] for user in alias['users']]
        other = ids['b' if key == 'a' else 'a']
        for user in site['users']:
            rights = user.get('mcdata') or {}
            if user.get('mcdata_id') == ids[key][1]:
                rights.update(functional_alias_takeover=True, functional_alias_query=True)
            if user.get('mcdata_id') == ids['a'][0]:  # another user's affiliations (TS 24.282 clauses 8.3.2.8 to 8.3.2.10)
                rights.update(request_affiliated_groups=True, affiliate_others=True, recommend_affiliation=True)
            if user.get('mcdata_id') in members:
                there = SYSTEMS['b' if key == 'a' else 'a']['domain']
                user['mcdata_groups'] = [f'sip:shared@{there}', f'sip:shared-listen@{there}']
            if user.get('mcdata_id'):
                there = SYSTEMS['b' if key == 'a' else 'a']['domain']
                user['mcdata_groups'] = [*user.get('mcdata_groups', []), f'sip:regroup-preconf@{there}']
            if user.get('mcdata_id') in members:
                # Copies in the message store of the user's own system (TS 24.282 clause 21.3), once the client asks for it.
                rights.update(store_comms=True, store_private_comms=True,
                              store_group_comms=[f'sip:shared@{system["domain"]}' for system in SYSTEMS.values()])
                # Ad hoc group emergency alerts.
                rights.update(adhoc_alert=True, adhoc_alert_cancel=True, adhoc_alert_participants=True)
            if rights.get('targets'):
                rights['targets'] += other
            if rights.get('incoming_from'):  # not from the partner's third user, whom it refuses
                rights['incoming_from'] += other[:2] + other[3:]
        save(path, site)
    # The IP applications behind the clients of system b are in a network of their own (TS 24.582 clause 13.1.1).
    for role in ROLES:
        path = directory / f'b/generated/{role}.json'
        config = load(path)
        config['mcdata']['ipconn']['address'] = config['mcdata']['ipconn']['address'].replace('10.77.0.', '10.78.0.')
        save(path, config)


# ------------------------------------------------------------------------------
def video_sessions(directory):
    """MCVideo pre-established sessions (TS 24.281 clause 8), as --pre-established has them for MCPTT: allowed by the
    servers, and made by the clients on command (mcvideo-pre-establish)."""
    for key in SYSTEMS:
        for name in ('mcvideo-server', *ROLES):
            path = directory / key / f'generated/{name}.json'
            config = load(path)
            config['mcvideo'].update(dict(pre_established=True) if name in ROLES else dict(resource_sharing='rx'))
            save(path, config)


# ------------------------------------------------------------------------------
def answering_kms(directory):
    """The second user of each system finds the KMS of the other system's second user in the user profile
    (<PrivateCallKMSURI>, TS 24.379 clause 6.2.8.3.9), and system b's first user that of system a's first. The user who
    answers a first-to-answer call makes its key, and no KMS Redirect Response corrects that one, as it does for a
    caller: system a's first user is left to it."""
    ids = {key: [load(directory / key / f'generated/{role}.json')['mcptt']['user_id'] for role in ROLES[:2]] for key in SYSTEMS}
    callers = {ids['a'][1]: ids['b'][1], ids['b'][1]: ids['a'][1], ids['b'][0]: ids['a'][0]}
    for key in SYSTEMS:
        path = directory / key / 'generated/site.json'
        site = load(path)
        kms = site['partner_systems'][0].get('kms')
        for user in site['users']:
            if kms and (caller := callers.get(user['mcptt_id'])):
                private = user['private_call']
                private['targets'] = sorted({*private.get('targets', []), caller})
                private['target_kms'] = {caller: kms}
        save(path, site)


# ------------------------------------------------------------------------------
def partner_bundle(directory, key):
    """The CAs of both systems in one file (TS 33.180 clause 6.1.1, TS 33.310), as a volume."""
    bundle = directory / key / 'generated/tls/ca-partners.crt'
    bundle.write_text(''.join((directory / name / 'generated/tls/ca.crt').read_text() for name in SYSTEMS))
    bundle.chmod(0o644)
    return dict(type='bind', source=str(bundle), target='/config/tls/ca-partners.crt', read_only=True)


# ------------------------------------------------------------------------------
def new_spk():
    """An SPK (TS 33.180 clause 5.5)."""
    return dict(id=0x30000000 | secrets.randbits(28), key=secrets.token_hex(16), rand=secrets.token_hex(16))


# ------------------------------------------------------------------------------
def gateways_of(directory, key, network, spks):
    """A gateway server of each service and the HTTP proxy as the edges of one system (TS 24.379 clause 6.8, TS 24.281
    clause 6.9, TS 33.180 clause 11.1.3). spks: by service, the SPK of its two gateways; the server and its gateway get
    one of their own."""
    lab, domain = directory / key, SYSTEMS[key]['domain']
    partner = SYSTEMS['b' if key == 'a' else 'a']['domain']
    tls, path = lab / 'generated/tls', lab / 'compose.json'
    compose = load(path)
    compose['networks']['interconnect'] = dict(name=network, external=True)
    compose['services']['crl']['networks'] = {
        'mcx': dict(aliases=[f'crl.{domain}'], gw_priority=1),
        'interconnect': dict(aliases=[f'crl.{domain}']),
    }
    files = ['content-server'] if 'mcdata' in spks else []
    for name in ('gms', 'kms', 'idms', *files):
        compose['services'][name]['networks'] = {'mcx': dict(aliases=[f'{name}.{domain}'])}
    bundle = partner_bundle(directory, key)

    def certificate(role):
        return [dict(type='bind', source=str(tls / f'{role}.{end}'), target=f'/config/tls/{role}.{end}',
                     read_only=True) for end in ('crt', 'key')]  # fmt: skip

    def edge(name):
        alias = EXCHANGES[name]
        return {'mcx': dict(aliases=[name], gw_priority=1), 'interconnect': dict(aliases=[f'{alias}.{domain}'])}

    def gateway_of(service, spk):
        """The gateway: a copy of the server's service in the lab with a configuration of its own."""
        name = f'{service}-gateway'
        exchange, clear = EXCHANGES[name], '--disable-tls' in compose['services'][f'{service}-server']['command']
        server = load(lab / f'generated/{service}-server.json')
        gateway = json.loads(json.dumps(compose['services'][f'{service}-server']))
        kept = ('/artifacts', '/config/tls/ca.crt')
        config_path = lab / f'generated/{name}.json'
        gateway.update(
            entrypoint=['/usr/local/bin/openmcx-gateway'],
            command=['--config', f'/config/{name}.json'] + ['--disable-tls'] * clear,
            image=gateway['image'].replace(f'openmcx-{service}-server', 'openmcx-gateway'),
            networks=edge(name),
            depends_on={'crl': dict(condition='service_healthy')},
            volumes=[volume for volume in gateway['volumes'] if volume['target'] in kept]
            + [*certificate(name), *certificate(exchange), bundle,
               dict(type='bind', source=str(config_path), target=f'/config/{name}.json', read_only=True)],
        )  # fmt: skip
        gateway.pop('ports', None)
        gateway['healthcheck']['test'] = [
            word.replace(f'/artifacts/{service}-server/', f'/artifacts/{name}/') for word in gateway['healthcheck']['test']
        ]
        compose['services'][name] = gateway
        (lab / f'artifacts/{name}').mkdir(parents=True, exist_ok=True)

        inside = new_spk() if spk else None
        own_uri, partner_uri = f'sip:{name}@{domain}', f'sip:partner-{partner}@{domain}'

        def side(host, identity, role, authority):
            media = dict(advertise=host)
            if service == 'mcdata':
                media.update(msrp_port=20000, tunnel_port=30000)
            else:
                media.update(rtp_port=20000, floor_port=30000)
            if service == 'mcvideo':
                media['video_port'] = 25000
            return dict(sip=dict(listen='0.0.0.0', advertise=host, port=GATEWAY_PORT, identity=identity,
                                 core_uri=f'sip:{service}-server:5061;transport=tls', session_expires=90),
                        media=media,
                        tls=dict(ca_file=f'/config/tls/{authority}', cert_file=f'/config/tls/{role}.crt',
                                 key_file=f'/config/tls/{role}.key'))  # fmt: skip

        entry = dict(host=f'{exchange}.{partner}', service_uri=f'sip:{name}@{partner}', internal_uri=partner_uri)
        known = dict(host=f'{service}-server', service_uri=server[service]['service_uri'])
        if spk:
            entry['spk'], known['spk'] = spk, inside
        # The wire profile of the protected MCData signalling is that of the server.
        security = {'key_parameter_profile': server['security']['key_parameter_profile']} if 'security' in server else None
        save(config_path, dict(
            {'security': security} if service == 'mcdata' and security else {},
            **side(name, partner_uri, name, 'ca.crt'),
            external=side(f'{exchange}.{domain}', own_uri, exchange, 'ca-partners.crt'),
            control_fifo='/run/mcx/control', status_file=f'/artifacts/{name}/status.json',
            gateway=dict(service=service, service_uri=own_uri, server=known, partners={partner: entry})))  # fmt: skip

        # The server knows the partner by its gateway.
        peer = dict(host=name, service_uri=partner_uri, mutual_aid='groups')
        if spk:
            peer.update(spk=inside, kms_uri=f'https://kms.{partner}:8443')
        server[service]['interconnection'] = dict(alias_refresh_s=5, partners={partner: peer})
        save(lab / f'generated/{service}-server.json', server)

    for service, spk in spks.items():
        gateway_of(service, spk)

    # HTTP between the systems: the GMS through its own proxy and the partner's.
    proxy = compose['services']['http-proxy']
    proxy['networks'] = edge('http-proxy')
    proxy['volumes'] += [*certificate('http-exchange'), bundle]
    proxy['command'] += ['--partner-listen', ':9444', '--partner-tls-cert', '/config/tls/http-exchange.crt',
                         '--partner-tls-key', '/config/tls/http-exchange.key',
                         '--partner-ca-file', '/config/tls/ca-partners.crt']  # fmt: skip
    proxy_config = load(lab / 'generated/http-proxy.json')
    proxy_config['partners'] = [dict(domain=partner, proxy=f'https://http-exchange.{partner}:9444',
                                     authorities=[f'{name}.{partner}:8443' for name in ('gms', *files)])]  # fmt: skip
    site = load(lab / 'generated/site.json')
    if files:  # one name for it: the partner's, so in full
        content = f'https://content-server.{domain}:8443'
        proxy_config['endpoints']['content'] = site['endpoints']['content_internal'] = content
        server = load(lab / 'generated/mcdata-server.json')
        server['mcdata']['fd']['content_server_internal'] = content
        save(lab / 'generated/mcdata-server.json', server)
    save(lab / 'generated/http-proxy.json', proxy_config)
    site['partner_proxy'] = 'https://http-proxy:9443'
    save(lab / 'generated/site.json', site)
    save(path, compose)


# ------------------------------------------------------------------------------
def interconnect(directory, key, network, spks):
    """Put the shared services of one system on the common network and make its MC service servers and GMS trust the
    partner's CA. spks: service -> the SPK of the two servers of the service (TS 33.180 clause 5.5), or None."""
    lab, domain = directory / key, SYSTEMS[key]['domain']
    path = lab / 'compose.json'
    compose = load(path)
    servers = {service: name for service, name in SERVERS.items() if service in spks}
    compose['networks']['interconnect'] = dict(name=network, external=True)
    content = ['content-server'] if 'mcdata' in servers else []
    for name in dict.fromkeys([*SHARED, *servers.values(), *content]):
        alias = dict(aliases=[f'{name}.{domain}'])
        compose['services'][name]['networks'] = {'mcx': dict(alias, gw_priority=1), 'interconnect': alias}
    compose['services']['kms']['networks'] = {'mcx': dict(aliases=[f'kms.{domain}'])}
    bundle = partner_bundle(directory, key)
    for name in (*servers.values(), 'gms', *content):
        compose['services'][name]['volumes'].append(bundle)
    save(path, compose)
    partner = SYSTEMS['b' if key == 'a' else 'a']['domain']
    for service, name in servers.items():
        config_path = lab / f'generated/{name}.json'
        config = load(config_path)
        config['tls']['ca_file'] = '/config/tls/ca-partners.crt'
        # The name both networks have for the server: its own clients and SIP core, and the partner, reach it by it.
        config['sip']['advertise'] = f'{name}.{domain}'
        if 'media' in config:
            config['media']['advertise'] = f'{name}.{domain}'
        # docs/DEVELOPER_GUIDE.md, "Interconnection": the partner's server, by the partner's domain.
        entry = dict(host=f'{name}.{partner}', service_uri=f'sip:{service}@{partner}', mutual_aid='groups')
        if spks[service]:
            entry.update(spk=spks[service], kms_uri=f'https://kms.{partner}:8443')
        config[service]['interconnection'] = dict(alias_refresh_s=5, partners={partner: entry})
        save(config_path, config)


# ------------------------------------------------------------------------------
def forget_partner_kms(directory):
    """System a's servers for calls do not know the KMS of the partner's users, so only the partner's server can tell a
    caller of a which one to use (TS 24.379 clause 11.1.1.3.2, TS 33.180 clause 5.2.8.4)."""
    for service in ('mcptt', 'mcvideo'):
        path = directory / f'a/generated/{SERVERS[service]}.json'
        if path.exists():
            config = load(path)
            for partner in config[service]['interconnection']['partners'].values():
                del partner['kms_uri']
            save(path, config)


# ------------------------------------------------------------------------------
def migration_data(sites, clients, account):
    """The MCData part: alice's account in system b has her rights of system a, and whoever may write to her there, or hear
    from her, may do so under her ID in system b."""
    primary, partner_id = (clients[key]['mcdata']['user_id'] for key in ('a', 'b'))
    there = f'https://http-proxy.{SYSTEMS["b"]["domain"]}:8443'
    own = next(user for user in sites['a']['users'] if user.get('mcdata_id') == primary)
    account['primary_mcdata_id'] = primary
    account['mcdata'] = {name: [entry for entry in value if entry != partner_id] if isinstance(value, list) else value
                         for name, value in own['mcdata'].items()}  # fmt: skip
    account['mcdata_groups'] = [f'sip:shared@{SYSTEMS["a"]["domain"]}']
    sites['b']['endpoints'].update({kind: f'{there}/{kind}' for kind in ('content', 'msgstore', 'notification')})
    for site in sites.values():
        for user in site['users']:
            for name in ('targets', 'incoming_from'):
                rights = (user.get('mcdata') or {}).get(name) or []
                if primary in rights and partner_id not in rights and user is not account:
                    rights.append(partner_id)


# ------------------------------------------------------------------------------
def migration(directory, network):
    """alice of system a may migrate to system b (docs/DEVELOPER_GUIDE.md, "Migration")."""
    labs = {key: directory / key for key in SYSTEMS}
    sites = {key: load(labs[key] / 'generated/site.json') for key in SYSTEMS}
    home, there = (SYSTEMS[key]['domain'] for key in ('a', 'b'))
    clients = {key: load(labs[key] / f'generated/{role}.json') for key, role in (('a', 'client-a'), ('b', 'client-d'))}
    primary, partner_id = (clients[key]['mcptt']['user_id'] for key in ('a', 'b'))
    # The services between the systems (a client has an MCData section in any lab).
    services = {service: server for service, server in SERVERS.items() if service in clients['a']
                and 'interconnection' in load(labs['a'] / f'generated/{server}.json')[service]}  # fmt: skip
    video, data = 'mcvideo' in services, 'mcdata' in services

    # System a: what alice's client learns of system b from the user profile.
    entry = sites['a']['partner_systems'][0]
    proxy = f'https://http-proxy.{there}:8443'
    entry.update(issuer=sites['b']['issuer'], oauth_client_id=sites['b']['oauth_client_id'],
                 service_uri=sites['b']['service_uri'],
                 endpoints=dict(sites['b']['endpoints'], cms=f'{proxy}/cms', gms=f'{proxy}/gms'))  # fmt: skip
    if video:
        entry['mcvideo_service'] = sites['b']['mcvideo_service']
    if data:
        entry['mcdata_service'] = sites['b']['mcdata_service']
    next(user for user in sites['a']['users'] if user['mcptt_id'] == primary)['migrate_to'] = [there]
    # The network of each system (TS 24.484 clause 4.2.2.1.2.2.2), b's also in what a says of it. carol may write the user
    # profile documents of the others.
    for key, plmn in PLMNS.items():
        sites[key].setdefault('ue_init_config', {})['plmn'] = plmn
    entry['ue_init_config'] = dict(entry.get('ue_init_config') or {}, plmn=PLMNS['b'])
    carol = load(labs['a'] / 'generated/client-b.json')['mcptt']['user_id']
    next(user for user in sites['a']['users'] if user['mcptt_id'] == carol)['config_management'] = True
    # System b: the key of a's IdMS, and alice's account, which has no password.
    sites['b']['partner_systems'][0].update(issuer=sites['a']['issuer'], idms_key_file='/config/partner-oidc-public.pem')
    account = next(user for user in sites['b']['users'] if user['mcptt_id'] == partner_id)
    account['primary_mcptt_id'] = primary
    account.pop('password', None)
    account['private_call'].update(callable=True)
    if video:
        account['primary_mcvideo_id'] = clients['a']['mcvideo']['user_id']
        account['mcvideo']['private_call'].update(allow=True, automatic_commencement=True, any_target=True, callable=True)
        for site in sites.values():
            for user in site['users']:
                if targets := user['mcvideo']['private_call'].get('targets'):
                    targets.append(clients['b']['mcvideo']['user_id'])
    if data:
        migration_data(sites, clients, account)
    # alice stays a member of the groups of both systems.
    shared = [f'sip:{name}@{domain}' for domain in (home, there) for name in ('shared', 'shared-chat')]
    account['groups'] += shared
    for site in sites.values():
        for group in site['groups']:
            if group['id'] in shared:
                group['members'].append(partner_id)
                if video:
                    group['mcvideo']['members'].append(clients['b']['mcvideo']['user_id'])
                if data and 'mcdata' in group:
                    group['mcdata']['members'].append(clients['b']['mcdata']['user_id'])
    for key, lab in labs.items():
        save(lab / 'generated/site.json', sites[key])
        for service, name in services.items():
            server = load(lab / f'generated/{name}.json')
            if key == 'b':
                if 'peers' in server:
                    server['peers'] = {user: f'client-a.{there}' if host == 'client-a' else host
                                       for user, host in server['peers'].items()}  # fmt: skip
                    server['peers'][clients['b'][service]['user_id']] = f'client-a.{home}'
                # Also with gateways: alice's client is in both systems' networks, each with servers of these names.
                server['sip']['advertise'] = f'{name}.{there}'
                if 'media' in server:
                    server['media']['advertise'] = f'{name}.{there}'
                if service == 'mcdata':
                    server['mcdata']['fd']['content_server'] = f'{proxy}/content'
            server[service]['interconnection']['state_file'] = f'/artifacts/{name}/migration.json'
            save(lab / f'generated/{name}.json', server)

    # alice's client: what no document gives (partners.<domain>).
    client, other = clients['a'], clients['b']
    address = f'client-a.{home}'
    core = other['sip']['core_uri'].replace('sip-core', f'sip-core.{there}')
    client['tls']['ca_file'] = '/config/tls/ca-partners.crt'
    client['mcptt']['network_settle_ms'] = 5000
    client['partners'] = {there: dict(
        sip=dict(core_uri=core, advertise=address, username=other['sip']['username'], password=other['sip']['password']),
        media=dict(advertise=address), trusted_core=f'sip-core.{there}', server_address=f'mcptt-server.{there}',
        tls=dict(cert_file='/config/tls/partner.crt', key_file='/config/tls/partner.key'),
        **{service: dict(group_id=other[service]['group_id']) for service in services})}  # fmt: skip
    if data:
        client['partners'][there]['endpoints'] = {kind: f'{proxy}/{kind}' for kind in ('msgstore', 'notification')}
    if 'security' in other:
        client['partners'][there]['security'] = other['security']
    save(labs['a'] / 'generated/client-a.json', client)

    composes = {key: load(labs[key] / 'compose.json') for key in SYSTEMS}
    composes['a']['networks']['partner'] = dict(name=network, external=True)
    composes['b']['networks']['mcx'] = dict(name=network, external=True)
    service = composes['a']['services']['client-a']
    service['networks'] = {'mcx': dict(gw_priority=1), 'partner': dict(aliases=[address])}
    tls = labs['b'] / 'generated/tls'
    service['volumes'] += [partner_bundle(directory, 'a')] + [
        dict(type='bind', source=str(tls / f'client-d.{end}'), target=f'/config/tls/partner.{end}', read_only=True)
        for end in ('crt', 'key')]  # fmt: skip
    services = composes['b']['services']
    del services['client-d']
    for name in ['client-a', *ACCESS, *(server for service, server in SERVERS.items() if service != 'mcptt' and service in clients['a'])]:
        networks = services[name].setdefault('networks', {})
        networks['mcx'] = dict(networks.get('mcx') or {}, aliases=[f'{name}.{there}'])
    # b's own client-a shares its bare name with alice's.
    own = load(labs['b'] / 'generated/client-a.json')
    own['sip']['advertise'] = own['media']['advertise'] = f'client-a.{there}'
    save(labs['b'] / 'generated/client-a.json', own)
    key = labs['a'] / 'generated/oidc-public.pem'
    for one in services.values():
        if any(volume['target'] == '/config/site.json' for volume in one.get('volumes', [])):
            one['volumes'].append(dict(type='bind', source=str(key), target='/config/partner-oidc-public.pem', read_only=True))
    path = labs['b'] / 'generated/http-proxy.json'
    config = load(path)
    config['public_authorities'].append(f'http-proxy.{there}:8443')
    save(path, config)
    # The name by which b's SIP core records itself in the routes (RFC 3261 section 16.6 step 4): one that a client of
    # both systems does not confuse.
    path = labs['b'] / 'generated/kamailio.cfg'
    text = path.read_text()
    for before in ('advertise ', 'sip:', '@'):
        text = text.replace(f'{before}sip-core:', f'{before}sip-core.{there}:')
    path.write_text(text.replace(f'alias="{there}"', f'alias="{there}"\nalias="sip-core"\nalias="sip-core.{there}"', 1))
    for name, compose in composes.items():
        save(labs[name] / 'compose.json', compose)


# ------------------------------------------------------------------------------
def prepare(directory, project, options, gateways=False, migrating=False, large=False, no_partner_kms=False):
    """Make both labs and connect them."""
    if migrating and '--pre-established' not in options:
        options = [*options, '--pre-established']  # the user also leaves a call over such a session to migrate
    if directory.exists():
        raise SystemExit(f'refusing to overwrite existing fixture {directory}')
    directory.mkdir(parents=True, mode=0o700)
    for key, system in SYSTEMS.items():
        save(directory / f'{key}.lab.json', lab_input(system, gateways))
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
    service_rights(directory)
    adhoc_rights(directory)
    regroup_rights(directory)
    alias_rights(directory)
    answering_kms(directory)
    video = '--mcvideo' in options
    if video:
        video_rights(directory)
        if '--pre-established' in options:
            video_sessions(directory)
    data = '--mcdata' in options
    if data:
        data_rights(directory)
        if large:
            large_files(directory)
    # Each service's servers have an SPK of their own.
    spks = {service: new_spk() if '--protected' in options else None for service in SERVERS
            if service == 'mcptt' or f'--{service}' in options}  # fmt: skip
    network = f'{project}-interconnect'
    for key in SYSTEMS:
        if gateways:
            gateways_of(directory, key, network, spks)
        else:
            interconnect(directory, key, network, spks)
    if no_partner_kms:
        forget_partner_kms(directory)
    lab = dict(project=project, network=network, gateways=gateways, mcvideo=video, mcdata=data,
               xml_protection='--xml-protection' in options,
               protected='--protected' in options, priority='--priority' in options, tls='--debug-sip' not in options)  # fmt: skip
    if migrating:
        lab.update(migration=True, access=f'{project}-b-own')
        migration(directory, lab['access'])
    for key in SYSTEMS:
        subprocess.run([*compose_command(directory, project, key), 'config', '--quiet'], check=True)
    save(directory / 'interconnect.json', lab)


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
    for network in filter(None, (lab['network'], lab.get('access'))):
        if subprocess.run(['docker', 'network', 'inspect', network], capture_output=True).returncode:
            subprocess.run(['docker', 'network', 'create', network], check=True, stdout=subprocess.DEVNULL)
    if 'kms' in load(directory / 'a/generated/site.json')['partner_systems'][0]:
        exchange_kms_certificates(directory, lab)
    both(lambda key: [*compose_command(directory, lab['project'], key), 'up', '-d', '--wait'], 'start')


# ------------------------------------------------------------------------------
def down(directory, lab):
    """Remove both systems with their volumes, and the common networks."""
    both(lambda key: [*compose_command(directory, lab['project'], key), 'down', '-v', '--remove-orphans'], 'removal')
    for network in filter(None, (lab['network'], lab.get('access'))):
        subprocess.run(['docker', 'network', 'rm', network], capture_output=True)


# ------------------------------------------------------------------------------
def smoke(directory, lab):
    """Each system's own scenarios of each service, in both systems at the same time."""
    data = [f'mcdata_{kind}_scenario' for kind in (['protected'] if lab['protected'] else ['sds', 'media', 'fd'])]
    for scenario in (['prearranged_scenario'] + ['mcvideo_group_call_scenario'] * lab['mcvideo']
                     + data * lab.get('mcdata', False)):  # fmt: skip
        if scenario.startswith('mcdata'):  # each of these expects empty inboxes and counters
            down(directory, lab)
            for status in directory.glob('?/artifacts/*/status.json'):
                status.unlink()
            up(directory, lab)
        both(lambda key: [sys.executable, str(ROOT / f'tests/integration/{scenario}.py'),  # noqa: B023
                          '--compose', str(directory / key / 'compose.json'),
                          '--artifacts', str(directory / key / 'artifacts'),
                          '--project', f'{lab["project"]}-{key}'], scenario)  # noqa: B023  # fmt: skip


# ------------------------------------------------------------------------------
def reach(directory, lab):
    """Each server (or gateway) of a service opens a mutual TLS connection to the other's SIP port, and none to a service
    not shared."""
    # With gateways: the gateway servers, over the names and certificates of their SIP exchanges.
    through = lab.get('gateways')
    services = [service for service in SERVERS if service == 'mcptt' or lab.get(service)]
    servers = [f'{service}-server' for service in services]
    hidden_names = ['sip-core', *servers, 'gms'] if through else ['sip-core']
    for key, other in (('a', 'b'), ('b', 'a')):
        domain = SYSTEMS[other]['domain']
        for service, server in zip(services, servers):
            container, shown = (f'{service}-gateway', EXCHANGES[f'{service}-gateway']) if through else (server, server)
            execute = [*compose_command(directory, lab['project'], key), 'exec', '-T', container]
            # curl speaks no SIP: a completed handshake is the point (exit status 0, or an error after the connection).
            result = subprocess.run(
                [*execute, 'curl', '--silent', '--show-error', '--verbose', '--max-time', '5', '--output', '/dev/null',
                 '--cacert', '/config/tls/ca-partners.crt', '--cert', f'/config/tls/{shown}.crt',
                 '--key', f'/config/tls/{shown}.key', f'https://{shown}.{domain}:5061/'],
                capture_output=True, text=True)  # fmt: skip
            if 'SSL certificate verify ok' not in result.stderr and 'SSL certificate verified' not in result.stderr:
                raise SystemExit(f'{key}: no TLS connection to {shown}.{domain}:\n{result.stderr}')
            for name in hidden_names:
                hosts = subprocess.run([*execute, 'getent', 'hosts', f'{name}.{domain}'], capture_output=True)
                if hosts.returncode == 0:
                    raise SystemExit(f'{key}: {name}.{domain} is reachable')
            print(f'{key}: {shown}.{domain} reached over mutual TLS; not reachable: {", ".join(hidden_names)}')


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
    parser.add_argument('--gateways', action='store_true', help='prepare only: interconnect through gateway servers')
    parser.add_argument('--migration', action='store_true', help='prepare only: alice may migrate to system b')
    parser.add_argument('--large-files', action='store_true', help='prepare only: files of up to 8 MiB instead of 4000 bytes')
    parser.add_argument('--partner-kms-unknown', action='store_true',
                        help="prepare only, with --protected: system a's servers are not told the partner's KMS")
    args, options = parser.parse_known_args()
    directory = args.directory.resolve()
    if args.command == 'prepare':
        prepare(directory, args.project, options, args.gateways, args.migration, args.large_files,
                args.partner_kms_unknown)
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
