#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Chat group calls on a temporary group whose constituent groups two servers of one system control.

The lab is that of temporary_group_merge_scenario.py (prepare-prearranged-test.py --regroup --temporary-merge, with
--split or without): mcptt-south controls south (client-c, client-d), another server north (client-a, client-b) and the
temporary group. The clients of south join the chat temporary group session at mcptt-south, its non-controlling function.

Specifications: TS 24.379 clauses 10.1.2.3.1.1, 10.1.2.4.1.1, 10.1.2.4.1.1A and 10.1.2.5.1.1 to 10.1.2.5.1.8; TS 24.380
clauses 6.3.4.8 and 6.5.
"""

import argparse
import json
from pathlib import Path
import subprocess
import time

from lab_wait import holds

ROOT = Path(__file__).resolve().parents[2]
ROLES = ('client-a', 'client-b', 'client-c', 'client-d')
NORTH, SOUTH = ROLES[:2], ROLES[2:]


# ------------------------------------------------------------------------------
class Lab:
    """The clients and servers of the lab, and the checks passed."""

    def __init__(self, args):
        self.artifacts, self.checks = args.artifacts, []
        self.cli = [str(ROOT / '.cache/deps/docker-compose-linux-x86_64'), '-p', args.project, '-f',
                    str(args.compose.resolve())]  # fmt: skip
        generated = args.compose.resolve().parent / 'generated'
        configs = {role: json.loads((generated / f'{role}.json').read_text())['mcptt'] for role in ROLES}
        self.ids = {role: configs[role]['user_id'] for role in ROLES}
        self.north, self.south = configs['client-a']['group_id'], configs['client-c']['group_id']
        self.temporary = self.north.replace('-north@', '-temp-chat@')

    # ------------------------------------------------------------------------------
    def status(self, role):
        """The status a client or server writes; empty while it is missing or half written."""
        try:
            return json.loads((self.artifacts / role / 'status.json').read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    # ------------------------------------------------------------------------------
    def call_on(self, server, group):
        """The server's call on the group."""
        value = self.status(server).get('sessions') or []
        calls = list(value.values()) if isinstance(value, dict) else value
        return next((call for call in calls if call.get('group_id') == group), {})

    # ------------------------------------------------------------------------------
    def at_south(self):
        """The clients in the call of south at mcptt-south."""
        inside = self.call_on('mcptt-south', self.south).get('participants') or []
        return {role for role in ROLES if self.ids[role] in inside}

    # ------------------------------------------------------------------------------
    def at_control(self):
        """The clients in the call on the temporary group at its controlling function."""
        inside = self.call_on('mcptt-server', self.temporary).get('participants') or []
        return {role for role in ROLES if self.ids[role] in inside}

    # ------------------------------------------------------------------------------
    def linked(self):
        """South takes part in the call on the temporary group through its non-controlling function."""
        groups = self.call_on('mcptt-server', self.temporary).get('non_controlling_groups') or {}
        return bool((groups.get(self.south) or {}).get('active'))

    # ------------------------------------------------------------------------------
    def active(self, *roles):
        """These clients are in a call."""
        return all(self.status(role).get('call_state') == 'active' for role in roles)

    # ------------------------------------------------------------------------------
    def command(self, role, text):
        """A command of the client."""
        run = subprocess.run(self.cli + ['exec', '-T', role, 'mcx-client', '--config', f'/config/{role}.json', '--command', text],
                             capture_output=True, text=True, timeout=30)  # fmt: skip
        if run.returncode:
            raise RuntimeError(f'{role} {text}: {run.stderr.strip() or run.stdout.strip()}')

    # ------------------------------------------------------------------------------
    def check(self, label, condition):
        """Record the check, or fail with what everybody is doing."""
        if not condition:
            keys = ('group_id', 'affiliated', 'call_state', 'session_uri', 'talking', 'talkers', 'priority',
                    'received_packets', 'last_call_failure', 'last_error')  # fmt: skip
            found = {role: {key: self.status(role).get(key) for key in keys} for role in ROLES}
            found |= {server: {key: self.status(server).get(key) for key in ('sessions', 'regrouped_groups')}
                      for server in ('mcptt-server', 'mcptt-south')}  # fmt: skip
            raise AssertionError(label + ': ' + json.dumps(found)[:6000])
        self.checks.append(label)
        print(label, flush=True)

    # ------------------------------------------------------------------------------
    def wait(self, label, predicate, timeout=25):
        """The check once it holds, within the time."""
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.check(label, predicate())

    # ------------------------------------------------------------------------------
    def xcap(self, label, role, text):
        """A request about a temporary group, which the GMS grants."""
        before = (self.status(role).get('xcap_last') or {}).get('seq', 0)
        self.command(role, text)
        self.wait(label, lambda: (last := self.status(role).get('xcap_last') or {}).get('seq', 0) > before
                  and last.get('status') == 200, 30)  # fmt: skip

    # ------------------------------------------------------------------------------
    def select(self, label, choice):
        """The clients select their groups and are affiliated."""
        for role, group in choice.items():
            self.command(role, f'group {group}')
        self.wait(label, lambda: all(self.status(role).get('group_id') == group and self.status(role).get('affiliated')
                                     for role, group in choice.items()), 40)  # fmt: skip

    # ------------------------------------------------------------------------------
    def joins(self, label, role):
        """The client joins, one of south at mcptt-south."""
        self.command(role, 'chat')
        where = self.at_south if role in SOUTH else self.at_control
        self.wait(f'{label} {role} joins at {"mcptt-south" if role in SOUTH else "mcptt-server"}',
                  lambda: self.active(role) and role in where())  # fmt: skip

    # ------------------------------------------------------------------------------
    def speech(self, label, talker, listeners):
        """The talker is heard by the listeners, and the floor is free again."""
        before = {role: self.status(role).get('received_packets', 0) for role in listeners}
        self.command(talker, 'ptt /artifacts/speech/alpha.wav')
        self.wait(f'{label} {talker} talks and {", ".join(listeners)} hear it',
                  lambda: all(self.status(role).get('received_packets', 0) >= before[role] + 100 for role in listeners))  # fmt: skip
        self.quiet(label)

    # ------------------------------------------------------------------------------
    def quiet(self, label):
        """Nobody talks."""
        self.wait(f'{label} the floor is free', lambda: not any(
            self.status(role).get('talking') or self.status(role).get('talkers') for role in ROLES))  # fmt: skip

    # ------------------------------------------------------------------------------
    def released(self, label):
        """Everybody leaves, and no server has a call."""
        for role in ROLES:
            if self.active(role):
                self.command(role, 'hangup')
        self.gone(label)

    # ------------------------------------------------------------------------------
    def gone(self, label):
        """No client is in a call and no server has one."""
        self.wait(f'{label} no call is left', lambda: all(self.status(role).get('call_state') == 'idle' for role in ROLES)
                  and not self.call_on('mcptt-server', self.temporary)
                  and not self.call_on('mcptt-south', self.south), 40)  # fmt: skip


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.wait('TC-01 four clients affiliated to their own groups',
             lambda: all(lab.status(role).get('authorized') and lab.status(role).get('affiliated') for role in ROLES), 90)  # fmt: skip
    lab.xcap('TC-01 a chat temporary group of north and south is formed', 'client-a',
             f'temporary-create temp-chat {lab.temporary} {lab.north},{lab.south} chat')  # fmt: skip
    lab.wait('TC-01 both servers have their group in it', lambda: all(
        (lab.status(server).get('regrouped_groups') or {}).get(group) == lab.temporary
        for server, group in (('mcptt-server', lab.north), ('mcptt-south', lab.south))), 30)  # fmt: skip
    lab.wait('TC-01 the clients are told',
             lambda: all(lab.temporary in (lab.status(role).get('regroups') or {}) for role in ROLES), 30)  # fmt: skip
    lab.select('TC-01 the clients select it', dict.fromkeys(ROLES, lab.temporary))

    lab.joins('TC-02', 'client-a')
    lab.wait('TC-02 mcptt-south takes part for south', lab.linked)
    lab.check('TC-02 nobody is invited', holds(lambda: not any(lab.active(role) for role in ROLES[1:]), 2))
    for role in ('client-c', 'client-d', 'client-b'):
        lab.joins('TC-02', role)
    lab.check('TC-02 each client is in the call of its own group\'s function',
              lab.at_south() == set(SOUTH) and lab.at_control() == set(NORTH))  # fmt: skip
    lab.speech('TC-02', 'client-a', ('client-b', 'client-c', 'client-d'))
    lab.speech('TC-02', 'client-d', ('client-a', 'client-b', 'client-c'))

    for role in NORTH:
        lab.command(role, 'hangup')
    lab.wait('TC-03 north has left: the call on the temporary group is over',
             lambda: not lab.call_on('mcptt-server', lab.temporary))  # fmt: skip
    lab.check('TC-03 the call of south goes on', holds(lambda: lab.active(*SOUTH), 1))
    lab.speech('TC-03', 'client-c', ('client-d',))
    lab.command('client-c', 'ptt /artifacts/speech/alpha.wav')
    lab.wait('TC-03 client-c talks', lambda: lab.status('client-c').get('talking'))
    before = lab.status('client-a').get('received_packets', 0)
    lab.joins('TC-03', 'client-a')
    lab.wait('TC-03 client-a hears client-c, who was talking',
             lambda: lab.status('client-a').get('received_packets', 0) >= before + 20)  # fmt: skip
    lab.quiet('TC-03')
    lab.speech('TC-03', 'client-a', SOUTH)
    lab.released('TC-03')

    lab.joins('TC-04', 'client-c')
    lab.wait('TC-04 the first of south has the temporary group called', lab.linked)
    lab.joins('TC-04', 'client-b')
    lab.speech('TC-04', 'client-c', ('client-b',))
    lab.speech('TC-04', 'client-b', ('client-c',))
    # An emergency calls the members who have not joined; client-c is in the call at mcptt-south already.
    lab.command('client-a', 'chat emergency')
    lab.wait('TC-05 an emergency of client-a calls those who have not joined', lambda: lab.active(*ROLES))
    # Not client-c: no procedure passes a change of the priority to a call of the non-controlling function (LIMITATIONS).
    called = ('client-a', 'client-b', 'client-d')
    lab.wait('TC-05 an emergency for the members at mcptt-server and the one called',
             lambda: all(lab.status(role).get('priority') == 'emergency' for role in called))  # fmt: skip
    lab.speech('TC-05', 'client-a', ('client-b', 'client-c', 'client-d'))
    lab.speech('TC-05', 'client-d', ('client-a', 'client-b', 'client-c'))
    lab.command('client-a', 'emergency off')
    lab.wait('TC-05 client-a ends the emergency', lambda: lab.status('client-a').get('priority') == 'normal')
    lab.released('TC-05')

    lab.joins('TC-06', 'client-a')
    lab.joins('TC-06', 'client-c')
    lab.xcap('TC-06 the temporary group is dissolved', 'client-a', 'temporary-delete temp-chat')
    lab.gone('TC-06')
    lab.wait('TC-06 the groups are free', lambda: not any(
        lab.status(server).get('regrouped_groups') for server in ('mcptt-server', 'mcptt-south')), 30)  # fmt: skip


# ------------------------------------------------------------------------------
def main():
    """Run the checks and write integration/temporary-group-chat.json."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--compose', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path, required=True)
    parser.add_argument('--project', default='openmcx-temporary-merge')
    args = parser.parse_args()
    if args.project == 'openmcx':
        parser.error('this scenario requires a separate test project')
    lab = Lab(args)
    result = dict(scenario='mcptt-temporary-group-chat', passed=False, checks=lab.checks)
    try:
        body(lab)
        result['passed'] = True
    except Exception as error:
        result['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        path = args.artifacts / 'integration/temporary-group-chat.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(dict(scenario=result['scenario'], passed=result['passed'], checks=len(lab.checks),
                              error=result.get('error', ''))), flush=True)  # fmt: skip


if __name__ == '__main__':
    main()
