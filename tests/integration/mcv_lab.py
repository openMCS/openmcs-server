#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The lab of the active MCVideo server probe (mcv_conformance.py): a debug-SIP MCVideo lab with probe-only users.

usage: mcv_lab.py prepare <lab dir> [--project mcvp] [--images mcvchecks] [--suite <openmcx-conformance-tests>]
                  [--protected]
       mcv_lab.py probe-users <lab dir>          (only the probe users, on a lab prepared otherwise)
       mcv_lab.py ext <lab dir>                  (only the extra users and groups of EXT_USERS / EXT_GROUPS)
       mcv_lab.py xs <lab dir>                   (only the cross-server variant of xs_lab; prepare --cross-server)

prepare runs, in this order:
 1. tools/prepare-prearranged-test.py --directory <lab> --project <project> --images <tag>
    --client-image openmcx-client:<tag> --mcvideo --debug-sip --log-level debug --private-call --group-management
    --location --remote-affiliation --functional-alias --regroup --adhoc --priority
    (no --protected / --xml-protection: the crafted UA has no keys, so SIP bodies, media and transmission control are
    in the clear; see MCV_PROBE.md "Protected rows" for a second lab);
    with --protected (the protected variant, e.g. lab-mcvp-prot, project mcvpp) also PROTECTED_FLAGS
    (--protected --xml-protection --key-parameters-iei 0x79, as the phase-1 lab mcvx): the crafted UA then uploads a
    CSK made by mcv_keys.py from the lab KMS's secrets (its user's keys as the KMS issues them);
 2. the suite's tools/lab-provision.py <lab> --images <tag> (the MCVideo rights of alice and bob that the client test
    cases use: emergency and imminent peril, ad hoc alerts, regroup, location configure/request, functional alias
    binding, affiliate others; ad hoc MCVideo group calls allowed in the service configuration);
 3. probe-users: four users with credentials and MCVideo profiles but no client container, served by one container
    "probe" (image openmcx-client:<tag>, idle: `sleep infinity`) from which the crafted UA runs (mcv_sip.py):
      probe-a, probe-b, probe-c  every MCVideo right (as alice and bob together), callable by anyone, members of every
                                 MCVideo group but video-closed, emergency/imminent peril/alert users of the groups'
                                 priority policies, users of the three functional aliases;
      probe-n                    no MCVideo right (as client-d: may neither call nor be called, no ad hoc call), a
                                 member of the same groups (for the refusals of an unauthorised user).
    Each gets: an IdMS account and MCVideo ID in site.json (the CMS builds its user profile from it), a SIP digest
    subscriber in sip-db.sql, a client configuration generated/probe-<x>.json (identities, passwords, TLS CA: the
    crafted UA reads it as cm_sip.py reads a client's), and an entry in mcvideo-server.json "peers" naming the probe
    container as its device host (the server checks the SDP address of a user's media against it).
 4. ext_lab: the extra probe users of EXT_USERS (probe-e, -x, -y, -l, -m, -v, -d, -i: rights combinations and limits)
    and the extra groups of EXT_GROUPS (video-ext, -ack, -tng3, -max, -policy, -disabled, ...: group document
    elements), and a 20 s private call timer (mcvideo.private_call.maximum_duration_ms).
    The real clients client-a to client-d stay as they are: the probe can call them and they call the probe users.
"""

import argparse
import copy
import hashlib
import json
import os
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUITE = Path('/home/ab/openmcx/worktrees/mcv-checks/openmcx-conformance-tests')
FLAGS = ['--mcvideo', '--debug-sip', '--log-level', 'debug', '--private-call', '--group-management', '--location',
         '--remote-affiliation', '--functional-alias', '--regroup', '--adhoc', '--priority']
FULL = ('probe-a', 'probe-b', 'probe-c')
NONE = ('probe-n',)
PROBES = FULL + NONE
PROTECTED_FLAGS = ['--protected', '--xml-protection', '--key-parameters-iei', '0x79']
# The XML variant (prepare --xml-only, mcv_cases_misc.py): the protected lab's keys (CSK upload, SPK between servers;
# prepare-prearranged-test.py takes --xml-protection only with --protected), then signalling_clear: XML confidentiality
# disabled in the service configuration toward clients and between servers.
XML_ONLY_FLAGS = PROTECTED_FLAGS
CONTAINER = 'probe'

# The MCVideo rights of a full probe user (site.json users[].mcvideo; the CMS renders the MCVideo user profile of
# TS 24.484 clause 9.3 from them, the server reads the same).
FULL_RIGHTS = dict(
    private_call=dict(allow=True, automatic_commencement=True, manual_commencement=True, force_auto_answer=True,
                      any_target=True, callable=True, emergency=True, emergency_any=True, emergency_cancel=True,
                      alert=True, alert_any=True, alert_cancel=True, ambient_remote=True, ambient_local=True),
    allow_remote_transmit=True, allow_revoke_transmit=True, allow_video_push_to_server=True,
    allow_video_pull_from_server=True,
    adhoc_call=dict(allow=True, modify=True, alert=True, alert_cancel=True, participation=True, emergency=True,
                    imminent=True),
    regroup=True,
    group_call=dict(emergency=True, imminent=True, imminent_cancel=True, alert=True, alert_cancel=True,
                    emergency_cancel=True),
    functional_alias_binding=True, functional_alias_takeover=True, functional_alias_query=True,
    location=dict(configure=True, request=True),
    request_affiliated_groups=True, affiliate_others=True,
)
NO_RIGHTS = dict(private_call=dict(allow=False, callable=False), adhoc_call=dict(allow=False, participation=True))


def load(path):
    return json.loads(Path(path).read_text())


def save(path, data):
    Path(path).write_text(json.dumps(data, indent=2) + '\n')


# ------------------------------------------------------------------------------
def probe_users(lab):
    lab = Path(lab).resolve()
    gen = lab / 'generated'
    site = load(gen / 'site.json')
    domain = site['domain']
    template = next(u for u in site['users'] if u['username'] == 'client-c')
    site['users'] = [u for u in site['users'] if u['username'] not in PROBES]
    sql = (gen / 'sip-db.sql').read_text()
    sql = '\n'.join(line for line in sql.splitlines() if not any(f"VALUES ('{p}'" in line for p in PROBES)) + '\n'
    server = load(gen / 'mcvideo-server.json')
    # The other MCVideo servers of a variant lab (mcvideo-south of --mcvideo-temporary-merge): the probe container is
    # the device host of the probe users there too.
    others = {path: load(path) for path in sorted(gen.glob('mcvideo-*.json')) if path.name != 'mcvideo-server.json'
              and 'mcvideo' in load(path)}
    client = load(gen / 'client-c.json')
    for name in PROBES:
        ids = {kind: f'sip:{name}.{kind}@{domain}' for kind in ('mc', 'mcptt', 'mcdata', 'mcvideo')}
        password, sip_password = secrets.token_hex(20), secrets.token_hex(20)
        user = copy.deepcopy(template)
        user.update(username=name, password=password, mc_id=ids['mc'], mcptt_id=ids['mcptt'],
                    sip_uri=f'sip:{name}@{domain}', sip_password=sip_password, client_id=f'urn:uuid:{uuid.uuid4()}',
                    mcdata_id=ids['mcdata'], mcvideo_id=ids['mcvideo'], ues=[f'urn:uuid:{uuid.uuid4()}'])
        user['mcvideo'] = copy.deepcopy(FULL_RIGHTS if name in FULL else NO_RIGHTS)
        user['private_call'] = dict(allow=name in FULL, callable=name in FULL)
        user['adhoc_call'] = dict(allow=name in FULL, participation=True)
        site['users'].append(user)
        # RFC 7616 section 3.4.2 hashes, as tools/provision.py writes them.
        plain = f'{name}:{domain}:{sip_password}'.encode()
        full = f'{name}@{domain}:{domain}:{sip_password}'.encode()
        values = "','".join(h.hexdigest() for h in (hashlib.md5(plain), hashlib.md5(full), hashlib.sha256(plain),
                                                     hashlib.sha256(full)))
        sql += (f"INSERT INTO subscriber(username,domain,password,ha1,ha1b,ha1_sha256,ha1b_sha256) VALUES "
                f"('{name}','{domain}','','{values}');\n")
        server['peers'][ids['mcvideo']] = CONTAINER
        server['peers'][ids['mcptt']] = CONTAINER
        for other in others.values():
            other.setdefault('peers', {})[ids['mcvideo']] = CONTAINER
            other['peers'][ids['mcptt']] = CONTAINER
        cfg = copy.deepcopy(client)
        cfg['sip'].update(advertise=CONTAINER, identity=f'sip:{name}@{domain}', username=name, password=sip_password)
        cfg['media']['advertise'] = CONTAINER
        cfg['oauth'].update(username=name, password=password)
        cfg['mcptt'].update(user_id=ids['mcptt'], client_id=user['client_id'])
        cfg['mcdata']['user_id'] = ids['mcdata']
        cfg['mcvideo']['user_id'] = ids['mcvideo']
        cfg['status_file'] = f'/artifacts/{name}/status.json'
        cfg['tls'] = dict(ca_file='/config/tls/ca.crt')
        save(gen / f'{name}.json', cfg)
    probes = {kind: [f'sip:{p}.{kind}@{domain}' for p in PROBES] for kind in ('mcptt', 'mcvideo', 'mcdata')}
    full = {kind: [f'sip:{p}.{kind}@{domain}' for p in FULL] for kind in ('mcptt', 'mcvideo')}
    for group in site['groups']:
        video = group.get('mcvideo')
        if not video or group['id'].startswith('sip:video-closed@'):
            continue
        group['members'] = [m for m in group['members'] if m not in probes['mcptt']] + probes['mcptt']
        video['members'] = [m for m in video['members'] if m not in probes['mcvideo']] + probes['mcvideo']
        if 'mcdata' in group:
            group['mcdata']['members'] = [m for m in group['mcdata']['members'] if m not in probes['mcdata']] + probes['mcdata']
        policy = video.get('priority_policy') or {}
        for key in ('emergency_users', 'emergency_cancel_users', 'imminent_users', 'imminent_cancel_users',
                    'alert_users', 'alert_cancel_users'):
            if key in policy:
                policy[key] = [m for m in policy[key] if m not in full['mcvideo']] + full['mcvideo']
    # The two-server variant (--mcvideo-temporary-merge): the constituent groups north (mcvideo-server) and south
    # (mcvideo-south) of a temporary group each get their own probes, so that a call on the temporary group reaches
    # probe-b and probe-c through the non-controlling function of south (a member of north is invited by the
    # controlling function directly, McServer::via_non_controlling): north probe-a, south probe-b, probe-c, probe-n.
    split = {'-north@': ('probe-a',), '-south@': ('probe-b', 'probe-c', 'probe-n')}
    for group in site['groups']:
        side = next((key for key in split if key in group['id']), None)
        if not side or not group.get('mcvideo') or not any('-south@' in g['id'] and g.get('mcvideo')
                                                         for g in site['groups']):
            continue
        drop = [p for p in PROBES if p not in split[side]]
        for kind, where in (('mcptt', group), ('mcvideo', group['mcvideo']), ('mcdata', group.get('mcdata'))):
            if where is not None:
                where['members'] = [m for m in where['members'] if m not in {f'sip:{p}.{kind}@{domain}' for p in drop}]
    for user in site['users']:
        if user['username'] in PROBES:
            user['groups'] = [g['id'] for g in site['groups'] if g.get('mcvideo') and not g['id'].startswith('sip:video-closed@')
                              and user['mcvideo_id'] in g['mcvideo']['members']]
    for alias in site.get('functional_aliases', []):
        if 'mcvideo_users' in alias:
            alias['mcvideo_users'] = [m for m in alias['mcvideo_users'] if m not in full['mcvideo']] + full['mcvideo']
    save(gen / 'site.json', site)
    (gen / 'sip-db.sql').write_text(sql)
    save(gen / 'mcvideo-server.json', server)
    for path, other in others.items():
        save(path, other)
    # The probe container: the client image, idle; the crafted UA runs in it (docker compose exec probe python3 -c).
    compose = load(lab / 'compose.json')
    base = copy.deepcopy(compose['services']['client-d'])
    volumes = [v for v in base['volumes'] if v['target'] in ('/artifacts', '/config/tls/ca.crt')]
    for name in PROBES:
        volumes.append(dict(type='bind', source=str(gen / f'{name}.json'), target=f'/config/{name}.json',
                            read_only=True, bind=dict(create_host_path=True)))
    base.update(entrypoint=['sleep'], command=['infinity'], volumes=volumes, environment={})
    base.pop('healthcheck', None)
    base['depends_on'] = {'sip-core': {'condition': 'service_healthy'}, 'mcvideo-server': {'condition': 'service_healthy'}}
    compose['services'][CONTAINER] = base
    save(lab / 'compose.json', compose)
    for name in PROBES:
        (lab / 'artifacts' / name).mkdir(parents=True, exist_ok=True)
    print(f'probe users {", ".join(PROBES)} in {lab}; container "{CONTAINER}"')


# ------------------------------------------------------------------------------
# Extra probe users and groups (the "ext" set: rights combinations, limits and group document elements the four probe
# users and the client test groups do not have). Added after probe_users, without changing the users and groups above:
# the extra users are members of the extra groups only, the extra groups have the four probe users and the extra
# users as members. Slots (mcv_sip.py SIP port 5071 + slot, media 20000 + 1000 * slot) follow probe-n's (3).
def _rights(**changes):
    """FULL_RIGHTS with changes: a key 'a.b' sets a nested right, a key 'a' a top-level one."""
    rights = copy.deepcopy(FULL_RIGHTS)
    for key, value in changes.items():
        top, _, sub = key.partition('__')
        if sub:
            rights.setdefault(top, {})[sub] = value
        else:
            rights[top] = value
    return rights


EXT_USERS = {
    # emergency (group, private, ad hoc) without the emergency alert rights; first-to-answer calls; remote group
    # selection for probe-b and probe-c
    'probe-e': (4, _rights(private_call__alert=False, private_call__alert_any=False, private_call__alert_cancel=False,
                           group_call__alert=False, group_call__alert_cancel=False, adhoc_call__alert=False,
                           adhoc_call__alert_cancel=False, private_call__first_to_answer=True)),
    # emergency and alerts, but neither the emergency cancellation nor the alert cancellation right
    'probe-x': (5, _rights(private_call__emergency_cancel=False, group_call__emergency_cancel=False,
                           private_call__alert_cancel=False, group_call__alert_cancel=False,
                           adhoc_call__alert_cancel=False)),
    # emergency and alerts with the alert cancellation right but not the emergency cancellation right; receives the
    # participant lists of ad hoc group emergency alerts
    'probe-y': (6, _rights(private_call__emergency_cancel=False, group_call__emergency_cancel=False,
                           adhoc_call__alert_participants=True)),
    # every right, at most 1 simultaneous group call (N6) and 3 affiliations (N2)
    'probe-l': (7, _rights(group_call__max_calls=1, max_affiliations=3)),
    # private calls with manual commencement only, no emergency private call; may not take part in ad hoc calls
    'probe-m': (8, _rights(private_call__automatic_commencement=False, private_call__emergency=False,
                           private_call__emergency_any=False, private_call__emergency_cancel=False,
                           adhoc_call__participation=False)),
    # no private calls, but ambient viewing and video push and pull
    'probe-v': (9, dict(private_call=dict(allow=False, callable=False, ambient_remote=True, ambient_local=True),
                        allow_video_push_to_server=True, allow_video_pull_from_server=True,
                        adhoc_call=dict(allow=False, participation=True))),
    # every right, with dedicated groups ("DedicatedGroup") for emergency, imminent peril and the emergency alert and
    # preconfigured ("UsePreConfigured") private emergency call and alert recipients (filled in below)
    'probe-d': (10, _rights(group_call__emergency_group='{ext}', group_call__imminent_group='{ext}',
                            group_call__alert_group='{ext}', private_call__emergency_any=False,
                            private_call__alert_any=False)),
    # every right, <ImplicitAffiliations> video-ext, video-ext2, video-ext3 (filled in below) and MaxAffiliationsN2 2
    'probe-i': (11, _rights(max_affiliations=2)),
    # every right but <allow-force-auto-answer> and the ad hoc emergency and imminent peril group calls
    'probe-f': (12, _rights(private_call__force_auto_answer=False, adhoc_call__emergency=False,
                            adhoc_call__imminent=False)),
}
EXT_SLOTS = {name: slot for name, (slot, _) in EXT_USERS.items()}

# The extra groups (all @<domain>); each a prearranged MCVideo group like video-field with these changes. The lists of
# the MCVideo priority policy (MCVideo IDs by user name) are the same in every extra group:
EXT_POLICY = dict(
    emergency_users=['probe-a', 'probe-b', 'probe-c', 'probe-e', 'probe-x', 'probe-y', 'probe-l', 'probe-d'],
    emergency_cancel_users=['probe-a', 'probe-b', 'probe-c', 'probe-e', 'probe-l', 'probe-d'],
    imminent_users=['probe-a', 'probe-b', 'probe-c', 'probe-e', 'probe-x', 'probe-y', 'probe-l', 'probe-d'],
    imminent_cancel_users=['probe-a', 'probe-b', 'probe-c', 'probe-e', 'probe-x', 'probe-y', 'probe-l', 'probe-d'],
    alert_users=['probe-a', 'probe-b', 'probe-c', 'probe-x', 'probe-y', 'probe-l', 'probe-d'],
    alert_cancel_users=['probe-a', 'probe-b', 'probe-c', 'probe-y', 'probe-l', 'probe-d'],
)
EXT_GROUPS = {
    'video-ext': {},                                                    # the plain extra group
    'video-ext2': {},                                                   # a second one (N2, N6)
    'video-ext3': {},                                                   # a third one (N2)
    'video-ack': dict(call_policy=dict(required_members=['probe-b'], acknowledgement_timeout_ms=3000)),   # TNG1
    'video-tng3': dict(call_policy=dict(maximum_duration_ms=8000), emergency_timeout_ms=5000),            # TNG3, TNG2
    'video-max': dict(call_policy=dict(max_participants=2)),            # <on-network-max-participant-count> 2
    'video-policy': dict(call_policy=dict(initiate_members=['probe-a'], join_members=['probe-a', 'probe-c'],
                                          conference_members=['probe-a'])),                               # 6.3.5.3/4
    'video-disabled': dict(disabled=True),                              # <on-network-disabled>
    'video-regrouped': dict(regrouped=True),                            # regrouped (warning 148)
    'video-noperil': dict(no_imminent=True),                            # nobody may make imminent peril calls
    'video-recv': dict(receive_only=['probe-b'], user_priorities={'probe-a': 3, 'probe-c': 2},
                       user_reception_priorities={'probe-a': 1, 'probe-c': 2}),                            # 14.3.3/14.3.6
    'video-extchat': dict(type='chat'),                                 # a chat group (N2, N6, emergency)
    'video-maxchat': dict(type='chat', call_policy=dict(max_participants=2)),                              # chat limit
    'video-min': dict(call_policy=dict(minimum_participants=3)),        # <on-network-minimum-number-to-start> 2
    'video-gms': {},                                                    # used by one case only (GMS subscription)
    'video-ackmax': dict(call_policy=dict(required_members=['probe-b'], acknowledgement_timeout_ms=3000,
                                          max_participants=2)),  # TNG1 and <on-network-max-participant-count> 2
}
EXT_TIMERS = dict(private_call_maximum_duration_ms=20000)   # mcvideo-server.json mcvideo.private_call


def ext_lab(lab):
    lab = Path(lab).resolve()
    gen = lab / 'generated'
    site = load(gen / 'site.json')
    domain = site['domain']
    template = next(u for u in site['users'] if u['username'] == 'probe-a')
    names = list(EXT_USERS)
    site['users'] = [u for u in site['users'] if u['username'] not in names]
    site['groups'] = [g for g in site['groups'] if g['id'].split('@')[0][4:] not in EXT_GROUPS]
    sql = (gen / 'sip-db.sql').read_text()
    sql = '\n'.join(line for line in sql.splitlines() if not any(f"VALUES ('{p}'" in line for p in names)) + '\n'
    server = load(gen / 'mcvideo-server.json')
    client = load(gen / 'probe-a.json')
    video = lambda name: f'sip:{name}.mcvideo@{domain}'
    ext_group = f'sip:video-ext@{domain}'
    for name, (slot, rights) in EXT_USERS.items():
        ids = {kind: f'sip:{name}.{kind}@{domain}' for kind in ('mc', 'mcptt', 'mcdata', 'mcvideo')}
        password, sip_password = secrets.token_hex(20), secrets.token_hex(20)
        user = copy.deepcopy(template)
        user.update(username=name, password=password, mc_id=ids['mc'], mcptt_id=ids['mcptt'],
                    sip_uri=f'sip:{name}@{domain}', sip_password=sip_password, client_id=f'urn:uuid:{uuid.uuid4()}',
                    mcdata_id=ids['mcdata'], mcvideo_id=ids['mcvideo'], ues=[f'urn:uuid:{uuid.uuid4()}'])
        rights = json.loads(json.dumps(rights).replace('{ext}', ext_group))
        if name == 'probe-e':
            rights['remote_group_selection'] = [video('probe-b'), video('probe-c')]
        if name == 'probe-d':
            rights['private_call'].update(emergency_recipients=[video('probe-b')], alert_recipients=[video('probe-b')])
        if name == 'probe-i':
            rights['implicit_affiliations'] = [f'sip:{g}@{domain}' for g in ('video-ext', 'video-ext2', 'video-ext3')]
        user['mcvideo'] = rights
        private = rights.get('private_call', {})
        user['private_call'] = dict(allow=private.get('allow', False), callable=private.get('callable', False))
        user['adhoc_call'] = dict(allow=rights.get('adhoc_call', {}).get('allow', False), participation=True)
        user['groups'] = [f'sip:{g}@{domain}' for g in EXT_GROUPS]
        site['users'].append(user)
        plain = f'{name}:{domain}:{sip_password}'.encode()
        full = f'{name}@{domain}:{domain}:{sip_password}'.encode()
        values = "','".join(h.hexdigest() for h in (hashlib.md5(plain), hashlib.md5(full), hashlib.sha256(plain),
                                                     hashlib.sha256(full)))
        sql += (f"INSERT INTO subscriber(username,domain,password,ha1,ha1b,ha1_sha256,ha1b_sha256) VALUES "
                f"('{name}','{domain}','','{values}');\n")
        server['peers'][ids['mcvideo']] = CONTAINER
        server['peers'][ids['mcptt']] = CONTAINER
        cfg = copy.deepcopy(client)
        cfg['sip'].update(identity=f'sip:{name}@{domain}', username=name, password=sip_password)
        cfg['oauth'].update(username=name, password=password)
        cfg['mcptt'].update(user_id=ids['mcptt'], client_id=user['client_id'])
        cfg['mcdata']['user_id'] = ids['mcdata']
        cfg['mcvideo']['user_id'] = ids['mcvideo']
        cfg['status_file'] = f'/artifacts/{name}/status.json'
        save(gen / f'{name}.json', cfg)
    members = list(PROBES) + names
    base = next(g for g in site['groups'] if g['id'] == f'sip:video-field@{domain}')
    for short, spec in EXT_GROUPS.items():
        group = copy.deepcopy(base)
        group['id'] = f'sip:{short}@{domain}'
        group['members'] = [f'sip:{m}.mcptt@{domain}' for m in members]
        group['mcdata']['members'] = [f'sip:{m}.mcdata@{domain}' for m in members]
        group.pop('floor_priority_caps', None)
        group['priority_policy'] = {k: [f'sip:{m}.mcptt@{domain}' for m in v] for k, v in EXT_POLICY.items()}
        policy = {k: [video(m) for m in v] for k, v in EXT_POLICY.items()}
        policy['emergency_timeout_ms'] = spec.get('emergency_timeout_ms', 300000)
        group['mcvideo'] = dict(members=[video(m) for m in members], priority_policy=policy)
        if 'call_policy' in spec:
            group['mcvideo']['call_policy'] = {k: ([video(m) for m in v] if isinstance(v, list) else v)
                                               for k, v in spec['call_policy'].items()}
        if spec.get('type'):
            group['type'] = spec['type']
        if spec.get('disabled'):
            group['disabled'] = True
        if spec.get('regrouped'):
            group['regrouped'] = True
        if spec.get('no_imminent'):
            for key in ('imminent_users', 'imminent_cancel_users'):
                group['priority_policy'][key] = []
                policy[key] = []
        if spec.get('receive_only'):
            group['priority_policy']['receive_only_users'] = [f'sip:{m}.mcptt@{domain}' for m in spec['receive_only']]
            policy['receive_only_users'] = [video(m) for m in spec['receive_only']]
        if spec.get('user_priorities'):
            group['mcvideo']['user_priorities'] = {video(m): v for m, v in spec['user_priorities'].items()}
        if spec.get('user_reception_priorities'):
            group['mcvideo']['user_reception_priorities'] = {video(m): v for m, v in
                                                             spec['user_reception_priorities'].items()}
        site['groups'].append(group)
    for user in site['users']:
        if user['username'] in PROBES:
            user['groups'] = [g for g in user['groups'] if g.split('@')[0][4:] not in EXT_GROUPS]
            user['groups'] += [f'sip:{g}@{domain}' for g in EXT_GROUPS]
    server['mcvideo'].setdefault('private_call', {})['maximum_duration_ms'] = EXT_TIMERS['private_call_maximum_duration_ms']
    # TS 24.281 clauses 9.2.1.3.1.1 step 3 and 9.2.2.3.1.1 step 3: local policy forbids probe-v group calls (109, 108).
    server['mcvideo']['local_policy'] = dict(no_prearranged_group_calls=[video('probe-v')],
                                             no_chat_group_calls=[video('probe-v')])
    save(gen / 'site.json', site)
    (gen / 'sip-db.sql').write_text(sql)
    save(gen / 'mcvideo-server.json', server)
    compose = load(lab / 'compose.json')
    service = compose['services'][CONTAINER]
    service['volumes'] = [v for v in service['volumes'] if v['target'] not in [f'/config/{n}.json' for n in names]]
    for name in names:
        service['volumes'].append(dict(type='bind', source=str(gen / f'{name}.json'), target=f'/config/{name}.json',
                                       read_only=True, bind=dict(create_host_path=True)))
        (lab / 'artifacts' / name).mkdir(parents=True, exist_ok=True)
    save(lab / 'compose.json', compose)
    print(f'extra probe users {", ".join(names)} and groups {", ".join(EXT_GROUPS)} in {lab}')


# ------------------------------------------------------------------------------
# The probe-peer variant (prepare --probe-peer; mcv_cases_misc.py): the probe container is also a configured peer
# server of mcvideo-server ("probe-peer", not controlling), so that a crafted UA in slot PEER_SLOT, sending straight to
# mcvideo-server (mcv_sip "direct") and listening on PEER_PORT, plays another participating server of the system:
# location requests and reports between participating functions (TS 24.281 clauses 18.2.2B, 18.2.3.3, 18.2.4.2),
# affiliation and functional alias PUBLISH and SUBSCRIBE of a participating server (clauses 8.2.2.3.3, 20.2.2.3.3,
# 20.2.2.3.4). The users PEER_USERS are served by probe-peer for location (<service>.location.peers).
PEER_SLOT = 13
PEER_PORT = 5071 + PEER_SLOT
PEER_NAME = 'probe-peer'
PEER_USERS = ('remote-x',)


def probe_peer(lab):
    lab = Path(lab).resolve()
    gen = lab / 'generated'
    server = load(gen / 'mcvideo-server.json')
    domain = load(gen / 'site.json')['domain']
    video = server['mcvideo']
    video.setdefault('servers', {})[PEER_NAME] = dict(host=CONTAINER, port=PEER_PORT, debug_port=PEER_PORT,
                                                      service_uri=f'sip:mcvideo-peer@{domain}', controlling=False)
    peers = video.setdefault('location', {}).setdefault('peers', {})
    for name in PEER_USERS:
        peers[f'sip:{name}.mcvideo@{domain}'] = PEER_NAME
    save(gen / 'mcvideo-server.json', server)
    print(f'peer server {PEER_NAME} (the probe container, port {PEER_PORT}) in {lab}')


# The split variant (prepare --split; mcv_cases_misc.py): separate participating (mcvideo-part-1, mcvideo-part-2) and
# controlling (mcvideo-server) MCVideo servers (prepare-prearranged-test.py --split, which takes no --location): the
# probe users are served by mcvideo-part-1 (the SIP core's default), probe-b and probe-c by mcvideo-part-2.
SPLIT_PART2 = ('probe-b', 'probe-c')


def split_routes(lab):
    path = Path(lab).resolve() / 'generated' / 'kamailio.cfg'
    text = path.read_text()
    lines = []
    for line in text.splitlines():
        if '$rU == "mcvideo") { $du = "sip:mcvideo-part-1:' in line and not any(f'"{p}"' in text for p in SPLIT_PART2):
            indent = line[:len(line) - len(line.lstrip())]
            port, transport = ('5060', 'tcp') if ':5060;' in line else ('5061', 'tls')
            for name in SPLIT_PART2:
                lines.append(f'{indent}if ($rU == "mcvideo" && $fU == "{name}") {{ $du = "sip:mcvideo-part-2:{port};'
                             f'transport={transport}"; $var(service_as) = 1; return; }}')
        lines.append(line)
    path.write_text('\n'.join(lines) + '\n')


# The peer-controller variant of the split lab (prepare --split --peer-controller; mcv_cases_peerctl.py): the
# participating function mcvideo-part-2 (probe-b, probe-c) takes the probe container as its controlling function
# ("probe-pctl", PSI sip:mcvideo-pctl@<domain>, SIP 5071 + PCTL_SLOT): its private, ad hoc and group calls go to a
# crafted UA in slot PCTL_SLOT that answers as a controlling MCVideo function would (Warning, P-Answer-State,
# mcvideo-info in its responses), which this system's controlling function does not send. mcvideo-part-1 and
# mcvideo-server stay as in the split lab.
PCTL_SLOT = 15
PCTL_NAME = 'probe-pctl'


def peer_controller(lab):
    gen = Path(lab).resolve() / 'generated'
    path = gen / 'mcvideo-part-2.json'
    if not path.exists():
        raise SystemExit('--peer-controller needs --split (mcvideo-part-2)')
    domain = load(gen / 'site.json')['domain']
    part = load(path)
    video = part['mcvideo']
    video.setdefault('servers', {})[PCTL_NAME] = dict(host=CONTAINER, debug_port=5071 + PCTL_SLOT,
                                                      service_uri=f'sip:mcvideo-pctl@{domain}', controlling=True)
    video['controller'] = PCTL_NAME
    save(path, part)
    print(f'mcvideo-part-2 controlled by {PCTL_NAME} (the probe container, port {5071 + PCTL_SLOT}) in {lab}')


# The cross-server variant (--cross-server, family xs, mcv_cases_xs.py): the probe container also plays two peer
# MCVideo functions of mcvideo-server, crafted UAs with "direct" connections (mcv_sip.py) listening on their own ports:
#   probe-ctl  (UA slot 19, SIP 5090, PSI sip:mcvideo-xs@<domain>)   controlling function of video-remote and
#              video-remotechat, participating function of probe-y (participating_servers);
#   probe-ctl2 (UA slot 18, SIP 5089, PSI sip:mcvideo-xs2@<domain>)  controlling function of video-remote2,
#              participating function of probe-x.
# probe-e's <RemoteGroupSelectionURIList> also names probe-y (a group selection change towards probe-ctl).
# Both are configured peers of mcvideo-server ("servers", controlling: true) on the probe container's address, so the
# requests probe-ctl sends straight to mcvideo-server:5060 are a peer's (peer_at takes the first peer by name, so
# probe-ctl2 only answers). The groups video-remote, video-remote2 (prearranged) and video-remotechat (chat) are copies
# of video-ext (members: the probe users and the extra users).
XS_PEERS = {'probe-ctl': (19, 'mcvideo-xs'), 'probe-ctl2': (18, 'mcvideo-xs2')}
XS_GROUPS = {'video-remote': ('probe-ctl', None), 'video-remotechat': ('probe-ctl', 'chat'),
             'video-remote2': ('probe-ctl2', None)}
XS_SERVED = {'probe-y': 'probe-ctl', 'probe-x': 'probe-ctl2'}


def xs_lab(lab):
    lab = Path(lab).resolve()
    gen = lab / 'generated'
    site = load(gen / 'site.json')
    domain = site['domain']
    server = load(gen / 'mcvideo-server.json')
    video = server['mcvideo']
    servers = video.setdefault('servers', {})
    for name, (slot, user) in XS_PEERS.items():
        servers[name] = dict(host=CONTAINER, debug_port=5071 + slot, service_uri=f'sip:{user}@{domain}',
                             controlling=True)
    controllers = video.setdefault('group_controllers', {})
    # TS 24.281 clauses 21.2.2.2 and 21.3.2.2 p2: probe-ctl2 is the controlling function tried after a 480 to a regroup
    # creation (MV.xs.11).
    video['regroup_controllers'] = ['probe-ctl2']
    base = next(g for g in site['groups'] if g['id'] == f'sip:video-ext@{domain}')
    site['groups'] = [g for g in site['groups'] if g['id'].split('@')[0][4:] not in XS_GROUPS]
    for short, (peer, kind) in XS_GROUPS.items():
        group = copy.deepcopy(base)
        group['id'] = f'sip:{short}@{domain}'
        if kind:
            group['type'] = kind
        site['groups'].append(group)
        controllers[group['id']] = peer
        for user in site['users']:
            if group['mcvideo'] and user.get('mcvideo_id') in group['mcvideo']['members'] and group['id'] not in user.get('groups', []):
                user.setdefault('groups', []).append(group['id'])
    # TS 24.281 clause 9.2.4.3.1: probe-e may change the selected group of probe-y too (a user served by probe-ctl).
    for site_user in site['users']:
        if site_user['username'] == 'probe-e':
            selection = site_user['mcvideo'].setdefault('remote_group_selection', [])
            yid = next(u['mcvideo_id'] for u in site['users'] if u['username'] == 'probe-y')
            if yid not in selection:
                selection.append(yid)
    video['participating_servers'] = {site_user['mcvideo_id']: XS_SERVED[site_user['username']]
                                      for site_user in site['users'] if site_user['username'] in XS_SERVED}
    save(gen / 'site.json', site)
    save(gen / 'mcvideo-server.json', server)
    print(f'cross-server peers {", ".join(XS_PEERS)} and groups {", ".join(XS_GROUPS)} in {lab}')


# The ad hoc-off variant (prepare --adhoc-off, mcv_cases_misc.py): the MCVideo service configuration document (CMS,
# site.json service_config) says ad hoc group calls are not supported (<allow-adhoc-group-call-support> false, TS 24.484
# clause 9.4.2.6); the server's own configuration is left as it is.
def adhoc_unsupported(lab):
    gen = Path(lab).resolve() / 'generated'
    site = load(gen / 'site.json')
    site['service_config']['mcvideo'].setdefault('adhoc_group_call', {})['allow'] = False
    save(gen / 'site.json', site)
    print(f'MCVideo service configuration without ad hoc group call support in {lab}')


def signalling_clear(lab):
    """The MCVideo service configuration with XML confidentiality toward clients and between servers disabled (the
    keys stay: a client may still send encrypted content, which the server decrypts, TS 24.281 clause 6.6.2.5)."""
    gen = Path(lab).resolve() / 'generated'
    site = load(gen / 'site.json')
    video = site['service_config']['mcvideo']
    video.setdefault('signalling_protection', {})['confidentiality'] = False
    video.setdefault('protection_between_servers', {})['allow_signalling'] = False
    save(gen / 'site.json', site)
    print(f'MCVideo signalling confidentiality disabled in {lab}')


# ------------------------------------------------------------------------------
# The required-member variant of the two-server lab (--south-required <probe user>, family ncs): the group document of
# south names the user <on-network-required> (call_policy required_members, TS 24.481), so that mcvideo-south, the
# non-controlling function of south, answers the controlling function's INVITE with a SIP 183 (Session Progress)
# (TS 24.281 clause 9.2.1.5.2.2 step 10) and sets <required> in its own INVITE to the controlling function (clause
# 6.3.4.1.4 step 4 f)). TNG1 8 s, then the call proceeds.
def south_required(lab, user):
    gen = Path(lab).resolve() / 'generated'
    site = load(gen / 'site.json')
    south = next((g for g in site['groups'] if g['id'].split('@')[0].endswith('-south') and g.get('mcvideo')), None)
    if south is None:
        raise SystemExit('--south-required: no MCVideo group south (prepare with --mcvideo-temporary-merge)')
    member = f'sip:{user}.mcvideo@{site["domain"]}'
    south['mcvideo']['call_policy'] = dict(south['mcvideo'].get('call_policy', {}), required_members=[member],
                                           acknowledgement_timeout_ms=8000, acknowledgement_action='proceed',
                                           setup_timeout_ms=20000)
    save(gen / 'site.json', site)
    print(f'{member} is the <on-network-required> member of {south["id"]} in {lab}')


# ------------------------------------------------------------------------------
def south_policy(lab, policy):
    """The two-server variant with a group document of south of its own (mcv_cases_ncg.py, lab-j-pol): `policy` (JSON)
    is merged into south's MCVideo call_policy; user names (probe-b, client-c, ...) in its lists become their MCVideo
    IDs. E.g. {"required_members": ["probe-c"], "acknowledgement_timeout_ms": 6000, "conference_members": ["probe-b"],
    "initiate_members": ["probe-b"], "priority_policy_from": "operations"}."""
    gen = Path(lab).resolve() / 'generated'
    site = load(gen / 'site.json')
    ids = {u['username']: u['mcvideo_id'] for u in site['users'] if u.get('mcvideo_id')}
    south = next(g for g in site['groups'] if g['id'].endswith('-south@' + site['domain']) and g.get('mcvideo'))
    changes = {k: [ids.get(x, x) for x in v] if isinstance(v, list) else v for k, v in json.loads(policy).items()}
    # "priority_policy_from": "<group user part>": south takes that group's MCVideo priority policy (the temporary
    # groups of north and south then take it too, McServer::group_profile).
    source = changes.pop('priority_policy_from', None)
    if source:
        other = next(g for g in site['groups'] if g['id'] == f'sip:{source}@{site["domain"]}')
        south['mcvideo']['priority_policy'] = copy.deepcopy(other['mcvideo']['priority_policy'])
    south['mcvideo'].setdefault('call_policy', {}).update(changes)
    save(gen / 'site.json', site)
    print(f'south call_policy {south["mcvideo"]["call_policy"]}')


# ------------------------------------------------------------------------------
def prepare(lab, project, images, suite, protected=False, extra=(), peer=False, split=False,
            cross_server=False, xml_only=False, adhoc_off=False, required=None, south=None, peer_ctl=False):
    lab = Path(lab).resolve()
    flags = [f for f in FLAGS if not (split and f == '--location')] + (['--split'] if split else [])
    subprocess.run([sys.executable, str(ROOT / 'tools/prepare-prearranged-test.py'), '--directory', str(lab),
                    '--project', project, '--images', images, '--client-image', f'openmcx-client:{images}'] + flags
                   + (PROTECTED_FLAGS if protected else []) + (XML_ONLY_FLAGS if xml_only and not protected else []) + list(extra),
                   check=True, cwd=ROOT)
    subprocess.run([sys.executable, str(Path(suite) / 'tools/lab-provision.py'), str(lab), '--images', images],
                   check=True, cwd=suite)
    probe_users(lab)
    ext_lab(lab)
    if peer:
        probe_peer(lab)
    if split:
        split_routes(lab)
    if peer_ctl:
        peer_controller(lab)
    if cross_server:
        xs_lab(lab)
    if xml_only:
        signalling_clear(lab)
    if adhoc_off:
        adhoc_unsupported(lab)
    if required:
        south_required(lab, required)
    if south:
        south_policy(lab, south)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('prepare', 'probe-users', 'ext', 'xs'))
    parser.add_argument('lab')
    parser.add_argument('--project', default='mcvp')
    parser.add_argument('--images', default='mcvchecks')
    parser.add_argument('--suite', default=str(SUITE))
    parser.add_argument('--protected', action='store_true', help='the protected variant (PROTECTED_FLAGS)')
    parser.add_argument('--mcvideo-temporary-merge', action='store_true',
                        help='the two-server variant (mcv_cases_nc.py): a second controlling MCVideo server, '
                        'mcvideo-south, controls the group south (prepare-prearranged-test.py --mcvideo-temporary-merge)')
    parser.add_argument('--probe-peer', action='store_true',
                        help='the probe container as a peer server of mcvideo-server (probe_peer, mcv_cases_misc.py)')
    parser.add_argument('--split', action='store_true',
                        help='separate participating and controlling MCVideo servers (split_routes, mcv_cases_misc.py)')
    parser.add_argument('--peer-controller', action='store_true',
                        help='with --split: mcvideo-part-2 controlled by a crafted UA in the probe container '
                        '(peer_controller, mcv_cases_peerctl.py)')
    parser.add_argument('--cross-server', action='store_true',
                        help='the cross-server variant (mcv_cases_xs.py): crafted peer functions probe-ctl and '
                        'probe-ctl2 in the probe container control video-remote, video-remotechat and video-remote2 '
                        '(xs_lab); or MCVP_CROSS_SERVER=1')
    parser.add_argument('--xml-only', action='store_true',
                        help='the protected keys with XML confidentiality disabled (XML_ONLY_FLAGS, signalling_clear)')
    parser.add_argument('--adhoc-off', action='store_true',
                        help='the MCVideo service configuration without ad hoc group call support (adhoc_unsupported)')
    parser.add_argument('--south-required', metavar='USER', default=os.environ.get('MCVP_SOUTH_REQUIRED') or None,
                        help='with --mcvideo-temporary-merge: the probe user is the <on-network-required> member of '
                        'south (family ncs; env MCVP_SOUTH_REQUIRED)')
    parser.add_argument('--south-policy', default=os.environ.get('MCVP_SOUTH_POLICY'),
                        help='with --mcvideo-temporary-merge: JSON merged into the call_policy of south (south_policy)')
    args = parser.parse_args()
    if os.environ.get('MCVP_CROSS_SERVER') == '1':
        args.cross_server = True
    if args.mcvideo_temporary_merge or os.environ.get('MCVP_TEMPORARY_MERGE') == '1':
        args.mcvideo_temporary_merge = True
    if args.action == 'prepare':
        prepare(args.lab, args.project, args.images, args.suite, args.protected,
                ['--mcvideo-temporary-merge'] if args.mcvideo_temporary_merge else [], args.probe_peer, args.split,
                args.cross_server, args.xml_only, args.adhoc_off,
                args.south_required, args.south_policy, args.peer_controller)
    elif args.action == 'xs':
        xs_lab(args.lab)
    elif args.action == 'ext':
        ext_lab(args.lab)
    else:
        probe_users(args.lab)


if __name__ == '__main__':
    main()
