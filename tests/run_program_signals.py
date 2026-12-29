#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The server programs outlive a write on a connection the peer has closed (SIGPIPE).

tests/run_program_signals.py program...
"""

import os
import subprocess
import sys

for program in sys.argv[1:]:
    # The program reports that its configuration is missing on an error output nobody reads any more.
    reader, writer = os.pipe()
    os.close(reader)
    result = subprocess.run([program, '--config', '/nonexistent'], stderr=writer, timeout=20)
    os.close(writer)
    # It ends with its own error; the signal would give -13.
    if result.returncode != 1:
        sys.exit(f'{program}: exit {result.returncode}')
    print(f'{program}: SIGPIPE ignored')
