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
import secrets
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

    # The MC service of the scenario: its users are named by this service's IDs, its server controls the calls.
    service = 'mcptt'
    shown = SHOWN
    # Whether alice's client is affiliated to all groups of its user profile, not only to the one selected.
    all_groups = False

    def __init__(self, name, description):
        parser = argparse.ArgumentParser(description=description)
        parser.add_argument('--directory', type=Path, required=True)
        self.directory = parser.parse_args().directory.resolve()
        self.name, self.checks = name, []
        self.lab = json.loads((self.directory / 'interconnect.json').read_text())
        # What of a system the other one reaches: its server, or with gateways its gateway server.
        server = f'{self.service}-server'
        exchange = dict(mcptt='sip-exchange', mcvideo='video-exchange', mcdata='data-exchange')[self.service]
        self.edge = (dict(service=f'{self.service}-gateway', name=exchange, uri=f'sip:{self.service}-gateway@')
                     if self.lab.get('gateways')
                     else dict(service=server, name=server, uri=f'sip:{self.service}@'))  # fmt: skip
        # A migration lab has no client for heidi's account: it is the one alice has in system b.
        absent = {'heidi'} if self.lab.get('migration') else set()
        self.users = [user for user in USERS if user not in absent]
        self.ids = {
            user: json.loads((self.directory / system / f'generated/{role}.json').read_text())[self.service]['user_id']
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
    def config(self, user):
        """The configuration of a user's client."""
        system, role = USERS[user]
        return json.loads((self.directory / system / f'generated/{role}.json').read_text())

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
    def key_known(self, user, group):
        """The user's client has got the group's key since it signed in, or logged off, the last time."""
        system, role = USERS[user]
        log = subprocess.run([*self.compose(system), 'logs', '--no-log-prefix', role], capture_output=True, text=True).stdout
        known = False
        for line in log.splitlines():
            if '"event":"signed_in"' in line or '"event":"log_off_started"' in line:
                known = False
            elif '"event":"group_key_installed"' in line:
                known = known or json.loads(line).get('group_id') == group
        return known

    # ------------------------------------------------------------------------------
    def logged_by(self, system, name, **fields):
        """Whether a system's server of the service has logged the event with these fields."""
        run = subprocess.run(self.compose(system) + ['logs', '--no-color', '--no-log-prefix', f'{self.service}-server'],
                             capture_output=True, text=True, check=True)  # fmt: skip
        events = (json.loads(line) for line in run.stdout.splitlines() if f'"event":"{name}"' in line)
        return any(event['event'] == name and fields.items() <= event.items() for event in events)

    # ------------------------------------------------------------------------------
    def sessions(self, system):
        """The calls a system's server controls."""
        value = self.role_status(system, f'{self.service}-server').get('sessions', [])
        return list(value.values()) if isinstance(value, dict) else value

    # ------------------------------------------------------------------------------
    def snapshot(self):
        """What a failed check shows."""
        clients = {user: {key: self.status(user).get(key) for key in self.shown} for user in self.users}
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
    def speech(self, label, talker, listeners, recording='alpha.wav'):
        """The talker sends a recording, which every listener receives; the floor is then released and idle."""
        before = {user: self.status(user).get('received_packets', 0) for user in listeners}
        self.command(talker, f'ptt /artifacts/speech/{recording}')
        self.wait(f'{label} floor granted to {talker}', lambda: self.status(talker).get('talking'))
        self.wait(f'{label} speech of {talker} received by {", ".join(listeners)}',
                  lambda: all(self.status(user).get('received_packets', 0) >= before[user] + 100
                              for user in listeners))  # fmt: skip
        self.wait(f'{label} floor released by {talker}',
                  lambda: not self.status(talker).get('talking')
                  and not any(self.status(user).get('talkers') for user in listeners))  # fmt: skip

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


# ------------------------------------------------------------------------------
class InterconnectVideoLab(InterconnectLab):
    """The same lab with --mcvideo, for scenarios of MCVideo (TS 24.281): video instead of speech."""

    service = 'mcvideo'
    # Users whose client sends no pictures (the Android app's test container).
    without_camera = ()
    shown = tuple(f'mcvideo_{key}' for key in (
        'affiliations', 'group', 'call_state', 'call_type', 'peer', 'transmitting', 'transmitter', 'frames_sent',
        'frames_received', 'undecoded', 'priority', 'group_key_id', 'private_key_id', 'receiving', 'reject_cause',
        'last_call', 'last_result')) + ('last_error',)  # fmt: skip

    # ------------------------------------------------------------------------------
    def video(self, user, key, default=None):
        """A field mcvideo_<key> of the status of a user's client."""
        return self.status(user).get(f'mcvideo_{key}', default)

    # ------------------------------------------------------------------------------
    def ready(self):
        """Every client of both systems is authorised and affiliated by MCVideo, and no call is going on."""
        self.wait(f'{len(self.users)} clients MCVideo authorized and affiliated in two systems',
                  lambda: all(self.video(user, 'authorized') and self.video(user, 'affiliated')
                              for user in self.users), 120)  # fmt: skip
        self.wait('no call at first', self.idle)

    # ------------------------------------------------------------------------------
    def idle(self):
        """No client is in an MCVideo call and neither server controls one."""
        return all(self.video(user, 'call_state', 'idle') == 'idle' for user in self.users) and not (
            self.sessions('a') or self.sessions('b')
        )

    # ------------------------------------------------------------------------------
    def active(self, *users):
        """Whether all these users are in an active call."""
        return all(self.video(user, 'call_state') == 'active' for user in users)

    # ------------------------------------------------------------------------------
    def equal_pictures(self, sender, receiver):
        """How many pictures of the receiver have a counterpart of the sender's, by time stamp; -1 when one differs."""
        sent, received = self.video(sender, 'sent_frames') or {}, self.video(receiver, 'received_frames') or {}
        common = [stamp for stamp in received if stamp in sent]
        return -1 if any(sent[stamp] != received[stamp] for stamp in common) else len(common)

    # ------------------------------------------------------------------------------
    def pictures(self, label, sender, viewers, others=(), ask=True, end=True):
        """The sender transmits; every viewer decodes its pictures, equal to those sent, and the others get none. The
        transmission is requested unless it began with the call (ask), and ended at last (end)."""
        before = {user: self.video(user, 'frames_received', 0) for user in (*viewers, *others)}
        if ask:
            self.command(sender, 'mcvideo-transmit')
        self.wait(f'{label} {sender} may transmit', lambda: self.video(sender, 'transmitting'))
        self.wait(f'{label} video of {sender} received by {", ".join(viewers)}',
                  lambda: all(self.video(user, 'frames_received', 0) >= before[user] + 15 for user in viewers), 40)
        self.wait(f'{label} the pictures are those sent',
                  lambda: all(self.equal_pictures(sender, user) >= 5 for user in viewers), 10)  # fmt: skip
        if others:
            self.check(f'{label} {", ".join(others)}: no video',
                       all(self.video(user, 'frames_received', 0) == before[user] for user in others))  # fmt: skip
        if end:
            self.command(sender, 'mcvideo-end')
            self.wait(f'{label} {sender} ends the transmission',
                      lambda: not any(self.video(user, 'transmitting') or self.video(user, 'transmitter')
                                      for user in (sender, *viewers)))  # fmt: skip

    # ------------------------------------------------------------------------------
    def sound(self, label, sender, viewers):
        """The sender's pictures come with sound: every viewer gets the frames that were sent."""
        viewers = [user for user in viewers if user not in self.without_camera]
        if sender in self.without_camera:
            return
        self.command(sender, 'mcvideo-sound on')
        self.command(sender, 'mcvideo-transmit')
        self.wait(f'{label} {sender} may transmit', lambda: self.video(sender, 'transmitting'))

        def equal(user):
            sent, received = self.video(sender, 'sent_sound') or {}, self.video(user, 'received_sound') or {}
            common = [stamp for stamp in received if stamp in sent]
            return len(common) >= 50 and all(sent[stamp] == received[stamp] for stamp in common)

        self.wait(f'{label} the sound of {sender} received by {", ".join(viewers)}, as it was sent',
                  lambda: all(equal(user) for user in viewers))  # fmt: skip
        self.command(sender, 'mcvideo-sound off')
        self.command(sender, 'mcvideo-end')
        self.wait(f'{label} {sender} ends the transmission',
                  lambda: not any(self.video(user, 'transmitting') or self.video(user, 'transmitter')
                                  for user in (sender, *viewers)))  # fmt: skip

    # ------------------------------------------------------------------------------
    def queued(self, label, first, second):
        """The second user asks while the first transmits, and is told a place in the queue."""
        self.command(first, 'mcvideo-transmit')
        self.wait(f'{label} {first} transmits', lambda: self.video(first, 'transmitting'))
        self.command(second, 'mcvideo-transmit')
        self.wait(f'{label} {second} waits', lambda: self.video(second, 'queue_position') == 1
                  and self.video(first, 'transmitting') and not self.video(second, 'transmitting'))  # fmt: skip

    # ------------------------------------------------------------------------------
    def follows(self, label, first, second):
        """The first user ends the transmission; the second, who waited, transmits next, and ends too."""
        self.command(first, 'mcvideo-end')
        self.wait(f'{label} {first} ends, {second} is next',
                  lambda: self.video(second, 'transmitting') and not self.video(first, 'transmitting'))  # fmt: skip
        self.command(second, 'mcvideo-end')
        self.wait(f'{label} {second} ends', lambda: not self.video(second, 'transmitting'))

    # ------------------------------------------------------------------------------
    def hang_up(self, label, *users):
        """These users leave the call; then no call is left."""
        for user in users:
            if self.video(user, 'call_state', 'idle') != 'idle':
                self.command(user, 'mcvideo-hangup')
        self.wait(f'{label} released', self.idle)

    # ------------------------------------------------------------------------------
    def refused(self, label, user, command, code, warning=''):
        """The user's call attempt fails with this status code and Warning text."""
        before = json.dumps(self.video(user, 'last_call'))
        self.command(user, command)
        self.wait(f'{label}: {code} {warning}'.rstrip(), lambda: (
            json.dumps(outcome := self.video(user, 'last_call') or {}) != before
            and self.video(user, 'call_state', 'idle') == 'idle'
            and outcome.get('status') == code and warning in outcome.get('warning', '')))  # fmt: skip


# ------------------------------------------------------------------------------
class InterconnectDataLab(InterconnectLab):
    """The same lab with --mcdata, for scenarios of MCData (TS 24.282): messages and files instead of speech."""

    service = 'mcdata'
    no_conference = ()  # users whose client does not subscribe to the conference event of a session
    storage_limit = True  # a client can be told to have no room for a message
    follows_others = True  # alice's client can see and change the affiliations and aliases of another user
    shown = tuple(f'mcdata_{key}' for key in (
        'authorized', 'affiliations', 'last_result', 'media_result', 'media_session', 'notifications',
        'media_notifications', 'last_krr', 'pck_kms', 'alert_state', 'alerts_received', 'alert_last_result',
        'group_emergency_state', 'group_imminent_state', 'conference', 'pre_session', 'fd_last_result', 'files',
        'files_sent', 'file_notifications', 'media_files', 'deferred_list', 'ipconn', 'ipconn_counters')) + ('last_error',)  # fmt: skip

    # ------------------------------------------------------------------------------
    def data(self, user, key, default=None):
        """A field mcdata_<key> of the status of a user's client."""
        return self.status(user).get(f'mcdata_{key}', default)

    # ------------------------------------------------------------------------------
    def ready(self):
        """Every client of both systems is authorised and affiliated by MCData. A server that an earlier scenario restarted
        does not know the users: their clients are started again."""
        def known(user):
            system, role = USERS[user]
            return self.ids[user] in json.dumps(self.role_status(system, 'mcdata-server').get('users') or {})

        # The server writes its status once a second: a user it does not know for longer is lost to it.
        until = time.monotonic() + 5
        while (lost := [user for user in self.users if self.data(user, 'authorized') and not known(user)]) and time.monotonic() < until:
            time.sleep(0.5)
        for system in 'ab':
            roles = [USERS[user][1] for user in lost if USERS[user][0] == system]
            if roles:
                self.restart_clients(system, roles)
        if lost:
            self.wait('the restarted servers know their users again', lambda: all(known(user) for user in self.users), 120)
        self.wait(f'{len(self.users)} clients MCData authorized and affiliated in two systems',
                  lambda: all(self.data(user, 'authorized') and self.data(user, 'affiliated')
                              for user in self.users), 120)  # fmt: skip

    # ------------------------------------------------------------------------------
    def restart_clients(self, system, roles):
        """Start clients of a system again."""
        subprocess.run([*self.compose(system), 'restart', '-t', '1', *roles], check=True, capture_output=True)

    # ------------------------------------------------------------------------------
    @staticmethod
    def unique(label):
        """A text that no other message has."""
        return f'{label}-{secrets.token_hex(4)}'

    # ------------------------------------------------------------------------------
    def with_text(self, user, key, text):
        """The received messages of a list of the client's status that have this text (all of them without one)."""
        return [entry for entry in self.data(user, key) or []
                if text is None or any(payload.get('text') == text for payload in entry.get('payloads', []))]  # fmt: skip

    # ------------------------------------------------------------------------------
    def inbox(self, user, text=None):
        """The messages a user has received."""
        return self.with_text(user, 'inbox', text)

    # ------------------------------------------------------------------------------
    def media_received(self, user, text=None):
        """The messages a user has received over the media plane."""
        return self.with_text(user, 'media_received', text)

    # ------------------------------------------------------------------------------
    def notified(self, user, message, sender):
        """The types of the disposition notifications of another user a user has for a message."""
        return [entry.get('type') for entry in self.data(user, 'notifications') or []
                if entry.get('message_id') == message and entry.get('from') == self.ids[sender]]  # fmt: skip

    # ------------------------------------------------------------------------------
    def send(self, label, user, command, code=202, warning=''):
        """A message over the signalling plane, answered with this status code and Warning text; its Message ID. One sent
        again after a KMS Redirect Response has a new one."""
        before = {entry['message_id'] for entry in self.data(user, 'sent') or []}
        self.command(user, command)

        def answered():
            last = self.data(user, 'last_result') or {}
            return (last.get('message_id') not in before and last.get('status') == code
                    and warning in last.get('warning', ''))  # fmt: skip

        self.wait(label, answered)
        return self.data(user, 'last_result')['message_id']

    # ------------------------------------------------------------------------------
    def send_media(self, label, user, target, text, code=200, warning=''):
        """A message over the media plane, whose INVITE is answered with this status code and Warning text."""
        before = (self.data(user, 'media_result') or {}).get('message_id')
        self.command(user, f'sds-media {target} {text}')

        def answered():
            result = self.data(user, 'media_result') or {}
            return (result.get('message_id') not in (None, before) and result.get('status') == code
                    and warning in result.get('warning', ''))  # fmt: skip

        self.wait(label, answered, 30)

    # ------------------------------------------------------------------------------
    def in_client(self, user, *arguments):
        """The output of a program in the container of a user's client."""
        system, role = USERS[user]
        run = subprocess.run([*self.compose(system), 'exec', '-T', role, *arguments], capture_output=True, text=True,
                             timeout=30, check=True)  # fmt: skip
        return run.stdout

    # ------------------------------------------------------------------------------
    def make_file(self, user, label, size=600):
        """A file of random text for a user's client to send: its name and its SHA-256 digest."""
        name = self.unique(label) + '.txt'
        self.in_client(user, 'sh', '-c', f'head -c {size} /dev/urandom | base64 -w0 | head -c {size} > /tmp/{name}')
        return name, self.in_client(user, 'sha256sum', f'/tmp/{name}').split()[0]

    # ------------------------------------------------------------------------------
    def offered(self, user, name):
        """The offer of a file a user has, or {}."""
        return next((entry for entry in self.data(user, 'files') or [] if entry.get('name') == name), {})

    # ------------------------------------------------------------------------------
    def send_file(self, label, user, command, code=202, warning=''):
        """A file over HTTP, answered with this status code and Warning text; its Message ID. One sent again after a KMS
        Redirect Response has a new one."""
        before = {entry['message_id'] for entry in self.data(user, 'files_sent') or []}
        self.command(user, command)

        def answered():
            last = self.data(user, 'fd_last_result') or {}
            return (last.get('message_id') not in before and last.get('status') == code
                    and warning in (last.get('warning') or ''))  # fmt: skip

        self.wait(label, answered)
        return self.data(user, 'fd_last_result')['message_id']

    # ------------------------------------------------------------------------------
    def file_notices(self, user, message, sender):
        """The types of another user's notifications a user has for a file."""
        return {entry.get('type') for entry in self.data(user, 'file_notifications') or []
                if entry.get('message_id') == message and entry.get('from') == self.ids[sender]}  # fmt: skip

    # ------------------------------------------------------------------------------
    def stored(self, system):
        """The files in a system's content server, by their names: the description, with "fetched" for one whose content
        is there."""
        script = ('for d in /data/files/*/; do [ -f "$d/meta.json" ] || continue; '
                  'cat "$d/meta.json"; echo; [ -f "$d/payload" ] && echo true || echo false; done')  # fmt: skip
        run = subprocess.run([*self.compose(system), 'exec', '-T', 'content-server', 'sh', '-c', script],
                             capture_output=True, text=True, timeout=30, check=True)  # fmt: skip
        lines = [json.loads(line) for line in run.stdout.splitlines() if line.strip()]
        return {entry['name']: dict(entry, fetched=fetched) for entry, fetched in zip(lines[::2], lines[1::2], strict=True)}
