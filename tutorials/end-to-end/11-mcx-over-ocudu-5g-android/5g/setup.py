#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""Tutorial 11's addition to tutorial 3's configuration, for a phone on a real 5G cell (docker-compose.yaml):

- the activations of MCX Admin offer the P-CSCF at 192.168.72.140, so that a phone whose card gives the app carrier
  privileges registers with IMS AKA (activation.ims_aka of mcxadmin.json);
- client-a, the phone's partner in the group operations, takes the MC servers' media from HOST_IP, the address the
  servers announce (tutorial 3, host-network.sh).
"""

import json
import os
from pathlib import Path

CONFIG = Path("/work/config")


def change(name, update):
    path = CONFIG / name
    data = json.loads(path.read_text())
    update(data)
    path.write_text(
        json.dumps(data, indent=2) + "\n"
    )  # keeps the file's owner and mode


change(
    "mcxadmin.json",
    lambda admin: admin["activation"].update(ims_aka={"pcscf": "192.168.72.140:5060"}),
)
change(
    "client-a.json", lambda client: client.update(server_address=os.environ["HOST_IP"])
)
print(
    "5G phone: the activations offer the P-CSCF 192.168.72.140:5060; client-a is the partner"
)
