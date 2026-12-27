#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The two interconnected systems of tools/interconnect-lab.py, as the interconnect_* scenarios drive them: a client is
named by its user (alice, bob, ...), a system by its key (a, b).

Specifications: none; the scenarios name theirs.
"""

import argparse
import json
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
USERS = {
    'alice': ('a', 'client-a'), 'carol': ('a', 'client-b'), 'erin': ('a', 'client-c'), 'grace': ('a', 'client-d'),
    'bob': ('b', 'client-a'), 'dave': ('b', 'client-b'), 'frank': ('b', 'client-c'), 'heidi': ('b', 'client-d'),
}  # fmt: skip
SHOWN = ('authorized', 'affiliated', 'group_id', 'call_state', 'call_type', 'call_group', 'private_peer', 'talking',
         'received_packets', 'priority', 'group_key_id', 'floor_denials', 'last_call_failure', 'last_error')  # fmt: skip


# ------------------------------------------------------------------------------
class InterconnectLab:
    """The running lab and the checks made on it."""

    # Whether alice's client is affiliated to all groups of its user profile, not only to the one selected.
    all_groups = False

    def __init__(self, name, description):
        parser = argparse.ArgumentParser(description=description)
        parser.add_argument('--directory', type=Path, required=True)
        self.directory = parser.parse_args().directory.resolve()
        self.name, self.checks = name, []
        self.lab = json.loads((self.directory / 'interconnect.json').read_text())
        # What of a system the other one reaches: its MCPTT server, or with gateways its gateway server.
        self.edge = (dict(service='mcptt-gateway', name='sip-exchange', uri='sip:mcptt-gateway@')
                     if self.lab.get('gateways')
                     else dict(service='mcptt-server', name='mcptt-server', uri='sip:mcptt@'))  # fmt: skip
        # A migration lab has no client for heidi's account: it is the one alice has in system b.
        absent = {'heidi'} if self.lab.get('migration') else set()
        self.users = [user for user in USERS if user not in absent]
        self.ids = {
            user: json.loads((self.directory / system / f'generated/{role}.json').read_text())['mcptt']['user_id']
            for user, (system, role) in USERS.items()
        }

    # ------------------------------------------------------------------------------
    def compose(self, system):
        """The Compose command of a system."""
        return [str(ROOT / '.cache/deps/docker-compose-linux-x86_64'), '-p', f'{self.lab["project"]}-{system}',
                '-f', str(self.directory / system / 'compose.json')]  # fmt: skip

    # ------------------------------------------------------------------------------
    def role_status(self, system, role):
        """The status.json of a role, or {} while it is missing or half written."""
        try:
            return json.loads((self.directory / system / 'artifacts' / role / 'status.json').read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    # ------------------------------------------------------------------------------
    def status(self, user):
        """The status of a user's client."""
        return self.role_status(*USERS[user])

    # ------------------------------------------------------------------------------
    def last_event(self, user, prefix, group):
        """The name of the last event of a user's client about a group whose name starts with the prefix."""
        system, role = USERS[user]
        run = subprocess.run(self.compose(system) + ['logs', '--no-color', '--no-log-prefix', role],
                             capture_output=True, text=True, check=True)  # fmt: skip
        for line in reversed(run.stdout.splitlines()):
            if f'"event":"{prefix}' in line and f'"group_id":"{group}"' in line:
                return json.loads(line)['event']
        return ''

    # ------------------------------------------------------------------------------
    def logged(self, user, name, **fields):
        """Whether a user's client has logged the event with these fields."""
        system, role = USERS[user]
        run = subprocess.run(self.compose(system) + ['logs', '--no-color', '--no-log-prefix', role],
                             capture_output=True, text=True, check=True)  # fmt: skip
        events = (json.loads(line) for line in run.stdout.splitlines() if f'"event":"{name}"' in line)
        return any(event['event'] == name and fields.items() <= event.items() for event in events)

    # ------------------------------------------------------------------------------
    def sessions(self, system):
        """The calls a system's MCPTT server controls."""
        value = self.role_status(system, 'mcptt-server').get('sessions', [])
        return list(value.values()) if isinstance(value, dict) else value

    # ------------------------------------------------------------------------------
    def snapshot(self):
        """What a failed check shows."""
        clients = {user: {key: self.status(user).get(key) for key in SHOWN} for user in self.users}
        return dict(clients, sessions={system: self.sessions(system) for system in ('a', 'b')})

    # ------------------------------------------------------------------------------
    def command(self, user, text):
        """Send a command to a user's client."""
        system, role = USERS[user]
        run = subprocess.run(
            self.compose(system)
            + ['exec', '-T', role, 'mcx-client', '--config', f'/config/{role}.json', '--command', text],
            capture_output=True, text=True, timeout=20)  # fmt: skip
        if run.returncode:
            raise RuntimeError(f'{user} {text}: {run.stderr.strip() or run.stdout.strip()}')

    # ------------------------------------------------------------------------------
    def check(self, label, condition):
        """Record the label when the condition holds, or fail."""
        if not condition:
            raise AssertionError(label + ': ' + json.dumps(self.snapshot()))
        self.checks.append(label)
        print(label, flush=True)

    # ------------------------------------------------------------------------------
    def wait(self, label, predicate, timeout=20):
        """Record the label once the predicate holds, or fail after timeout seconds."""
        deadline = time.monotonic() + timeout
        while not (held := predicate()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.check(label, held)

    # ------------------------------------------------------------------------------
    def ready(self):
        """Every client of both systems is authorised and affiliated, and no call is going on."""
        self.wait(f'{len(self.users)} clients authorized and affiliated in two systems',
                  lambda: all(self.status(user).get('authorized') and self.status(user).get('affiliated')
                              for user in self.users), 120)  # fmt: skip
        self.wait('no call at first', self.idle)

    # ------------------------------------------------------------------------------
    def idle(self):
        """No client is in a call and neither server controls one."""
        return all(self.status(user).get('call_state') == 'idle' for user in self.users) and not (
            self.sessions('a') or self.sessions('b')
        )

    # ------------------------------------------------------------------------------
    def adhoc_refused(self, label, caller, others):
        """With protected media an ad hoc group call needs a preconfigured group with all its users, which these labs do
        not have: 488 with warning 100 (TS 24.379 clause 17.4.2.1.1)."""
        self.command(caller, 'adhoc ' + ' '.join(self.ids[user] for user in others))
        self.wait(f'{label} refused with 488, no common preconfigured group',
                  lambda: 'ad hoc call setup: 488' in (self.status(caller).get('last_error') or ''))  # fmt: skip
        self.wait(f'{label} {caller} idle', lambda: self.status(caller).get('call_state') == 'idle')

    # ------------------------------------------------------------------------------
    def speech(self, label, talker, listeners, recording='alpha.wav'):
        """The talker sends a recording, which every listener receives; the floor is then released."""
        before = {user: self.status(user).get('received_packets', 0) for user in listeners}
        self.command(talker, f'ptt /artifacts/speech/{recording}')
        self.wait(f'{label} floor granted to {talker}', lambda: self.status(talker).get('talking'))
        self.wait(f'{label} speech of {talker} received by {", ".join(listeners)}',
                  lambda: all(self.status(user).get('received_packets', 0) >= before[user] + 100
                              for user in listeners))  # fmt: skip
        self.wait(f'{label} floor released by {talker}', lambda: not self.status(talker).get('talking'))

    # ------------------------------------------------------------------------------
    def rejected(self, user, code, warning=''):
        """A predicate: the user is idle after a call that failed with the status code and the Warning text."""

        def check():
            failure = self.status(user).get('last_call_failure') or {}
            return (
                self.status(user).get('call_state') == 'idle'
                and failure.get('status') == code
                and warning in failure.get('warning', '')
            )

        return check

    # ------------------------------------------------------------------------------
    def run(self, body):
        """Run the scenario's body, write its results file and print the closing line."""
        error = None
        try:
            body(self)
        except Exception as failure:  # reported in the result
            error = f'{type(failure).__name__}: {failure}'
        result = dict(scenario=self.name, passed=error is None, checks=self.checks)
        if error:
            result['error'] = error
        (self.directory / f'{self.name}.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(dict(result, checks=len(self.checks))))
        raise SystemExit(error is not None)
