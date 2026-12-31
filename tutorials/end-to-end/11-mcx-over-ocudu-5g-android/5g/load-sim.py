#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#
"""Give a SIM its subscription in the OAI 5G core of tutorials 11 and 12: PLMN 999/70, DNN mcptt, and the 5QI of the
default QoS flow, which must be the one of the PCF's policy: 69 in tutorial 11, 9 in tutorial 12 (--default-5qi 9).

    5g/load-sim.py --card-keys ~/.openmcx-secrets/cards.csv --card <ICCID>

The key file is the one of tools/load-card-keys.py: a CSV with the columns iccid, imsi, ki and opc, readable by its
owner only. The keys go to the database's client on its standard input: none appears on a command line, in a file or in
a log. The sequence number starts low; the card answers the first authentication with its own (AUTS) and the core
takes that over (TS 33.501 clause 6.1.3.3).
"""

import argparse
import csv
import json
import os
import pathlib
import re
import stat
import subprocess
import sys

PLMN = "99970"
PRIORITY = {69: 5, 9: 90}  # TS 23.501 table 5.7.4-1
DNN = {
    "mcptt": {
        "pduSessionTypes": {"defaultSessionType": "IPV4"},
        "sscModes": {"defaultSscMode": "SSC_MODE_1"},
        "5gQosProfile": {
            "5qi": 69,
            "arp": {
                "priorityLevel": 7,
                "preemptCap": "NOT_PREEMPT",
                "preemptVuln": "PREEMPTABLE",
            },
            "priorityLevel": 5,
        },
        "sessionAmbr": {"uplink": "100Mbps", "downlink": "100Mbps"},
    }
}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--card-keys", type=pathlib.Path, required=True)
    parser.add_argument("--card", required=True, help="the card's ICCID")
    parser.add_argument("--container", default="openmcx-oai-mysql")
    parser.add_argument("--default-5qi", type=int, choices=sorted(PRIORITY), default=69)
    args = parser.parse_args()
    DNN["mcptt"]["5gQosProfile"].update(
        {"5qi": args.default_5qi, "priorityLevel": PRIORITY[args.default_5qi]}
    )
    with args.card_keys.open(newline="") as handle:
        if os.fstat(handle.fileno()).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            sys.exit(f"{args.card_keys}: readable or writable by others; chmod 600 it")
        row = next(
            (row for row in csv.DictReader(handle) if row["iccid"] == args.card), None
        )
    if row is None:
        sys.exit(f"{args.card_keys} has no such card")
    imsi, ki, opc = row["imsi"], row["ki"], row["opc"]
    if not re.fullmatch(PLMN + r"\d{10}", imsi):
        sys.exit(
            f"the card is not of PLMN {PLMN[:3]}/{PLMN[3:]}, the one of 5g/mcx_core_config.yaml and the gNB"
        )
    if not all(re.fullmatch(r"[0-9a-fA-F]{32}", key) for key in (ki, opc)):
        sys.exit("ki and opc must be 32 hexadecimal digits")
    sqn = json.dumps(
        {
            "sqn": "000000000020",
            "sqnScheme": "NON_TIME_BASED",
            "lastIndexes": {"ausf": 0},
        }
    )
    sql = f"""
REPLACE INTO AuthenticationSubscription (ueid, authenticationMethod, encPermanentKey, protectionParameterId,
  sequenceNumber, authenticationManagementField, algorithmId, encOpcKey, supi)
  VALUES ('{imsi}', '5G_AKA', '{ki}', '{ki}', '{sqn}', '8000', 'milenage', '{opc}', '{imsi}');
REPLACE INTO AccessAndMobilitySubscriptionData (ueid, servingPlmnid, nssai)
  VALUES ('{imsi}', '{PLMN}', '{json.dumps({"defaultSingleNssais": [{"sst": 1}]})}');
REPLACE INTO SessionManagementSubscriptionData (ueid, servingPlmnid, singleNssai, dnnConfigurations)
  VALUES ('{imsi}', '{PLMN}', '{json.dumps({"sst": 1, "sd": "FFFFFF"})}', '{json.dumps(DNN)}');
"""
    done = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "-e",
            "MYSQL_PWD=test",
            args.container,
            "mysql",
            "-utest",
            "oai_db",
        ],
        input=sql,
        text=True,
        capture_output=True,
        check=False,
    )
    if done.returncode:
        # MySQL quotes the statement near an error: its text could hold a key
        sys.exit(
            f"{args.container}: the database refused the subscription (exit status {done.returncode})"
        )
    print(
        f"the SIM {imsi[:5]}…{imsi[-4:]} has a subscription in the 5G core: DNN mcptt, 5QI {args.default_5qi}"
    )


if __name__ == "__main__":
    main()
