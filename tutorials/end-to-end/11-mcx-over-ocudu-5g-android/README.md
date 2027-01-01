# Tutorial 11: MCX over a real 5G cell with a COTS UE (OCUDU gNB, OAI 5G core)

A **COTS UE** (commercial off-the-shelf user equipment), here a Motorola Moto G67 with Android and a programmable SIM card,
on a real 5G standalone cell, with OpenMCS behind it. The UE registers in the 5G core with the card's USIM; the OpenMCS
app registers in SIP with **IMS AKA** from the card's ISIM, through a **P-CSCF** and with its SIP inside **IPsec ESP**. When the UE calls, the MCPTT server asks the 5G core over **N5** for
the QoS of mission-critical voice: the UE gets a QoS flow with **5QI 65** on a radio bearer of its own, and the
speech stays clear when the cell is overloaded.

<p align="center"><img src="images/architecture.svg" width="900" alt="Tutorial 11: the COTS UE with its SIM card on the OCUDU gNB; through the UPF of the OAI 5G core it reaches the P-CSCF and the OpenMCS system; the MCPTT server asks the PCF for MCPTT QoS over N5; client-a is the call partner"></p>
<p align="center"><b>Figure 1: The COTS UE, the 5G cell, the 5G core and the OpenMCS system.</b></p>

<p align="center"><a href="images/setup.jpg"><img src="images/setup.jpg" width="900" alt="The setup on a desk: a mini PC with an OpenMCS sticker, a LibreSDR with four antennas, a Moto G67 with the app in a group call, a SIM card and a USB SIM card reader"></a></p>
<p align="center"><b>Figure 2: The hardware: the PC with the OpenMCS Server (MCPTT, MCData, MCVideo), the 5G core, the gNB and the test MC client (<code>client-a</code>); the SDR; the phone; in front, the SIM card and its reader. The sticker, the labels and the picture on the phone's screen (Figure 3) were added to the photo.</b></p>

| Part | What runs |
|---|---|
| COTS UE | Moto G67 with the OpenMCS MC Client (Android) and a sysmoISIM-SJA5 card of PLMN 999/70 |
| Radio | the [OCUDU](https://gitlab.com/ocudu/ocudu) gNB on a USRP B210 or a clone of it, band n78, 20 MHz |
| 5G core | [tutorial 3](../03-mcx-over-oai-5g/README.md)'s OAI 5G core, on PLMN 999/70, DNN `mcptt`, default QoS flow with 5QI 69 |
| MCX | tutorial 3's OpenMCS system, with the P-CSCF; `client-a`, a Linux MC client, is the UE's partner in the group `operations` |

<p align="center"><b>Table 1: The parts of the system.</b></p>

**Contents**

- [Prerequisites](#prerequisites)
- [Hardware and cost](#hardware-and-cost)
- [Create the configuration](#1-create-the-configuration)
- [Add the route from this computer to the COTS UE](#2-add-the-route-from-this-computer-to-the-cots-ue)
- [Start the 5G network and the OpenMCS servers](#3-start-the-5g-network-and-the-openmcs-servers)
- [Register the SIM card in the 5G core and the SIP core](#4-register-the-sim-card-in-the-5g-core-and-the-sip-core)
- [Connect the COTS UE to the 5G cell](#5-connect-the-cots-ue-to-the-5g-cell)
- [Start a call and observe the QoS flow](#6-start-a-call-and-observe-the-qos-flow)
- [Analyse the packet capture](#7-analyse-the-packet-capture)
- [Stop the lab](#8-stop-the-lab)
- [How each component handles 5QI 65](#how-each-component-handles-5qi-65)
- [Results: speech with and without 5QI 65 under load](#results-speech-with-and-without-5qi-65-under-load)

## Prerequisites

- **A Linux computer** with Docker and Docker Compose v2 (2.24 or later), a CPU with AVX-512 (for this gNB image), a
  USB 3 port, about 8 CPU cores free and **sudo** (step 2). The systems of the other tutorials must be stopped: this one uses the same
  ports and addresses.
- **A USB 3 SDR of the USRP B200 family** and the folder with its FPGA image.
- **The right to transmit** in band n78 where you are, or a shielded box.
- **A COTS UE: an Android phone with 5G standalone** in band n78, with the OpenMCS app of the `develop` build
  ([tutorial 3](../03-mcx-over-oai-5g/README.md#what-you-need)). This tutorial was made with a Moto G67.
- **A programmable card** with a USIM and an ISIM of PLMN 999/70 and an access rule for the app:
  [tutorial 10, section 6](../10-openmcx-ue-conformance-check/README.md#6-the-openmcs-mc-client-android) describes the
  card and the rule. The card's keys are in a CSV file with the columns `iccid`, `imsi`, `ki` and `opc`, readable by you only.

## Hardware and cost

About **500 EUR**, without the PC, the antennas and shipping:

| Item | Used in this tutorial | Price (approx.) |
|---|---|---|
| SDR | [LibreSDR B220 mini](https://www.aliexpress.com/item/1005008177145326.html), a clone of the USRP B210 (XC7A200T, AD9361); EU shop: [SDRstore.eu](https://www.sdrstore.eu/software-defined-radio/instruments/usrp/libresdr-b210-mini-b220-mini-2r2t-xc7a200tad9361-or-xc7a100tad9363-sdr-uhd-pluto-oai-compatible/) | 345 EUR |
| COTS UE | [Motorola Moto G67 5G](https://geizhals.de/motorola-moto-g67-256gb-pantone-arctic-seal-a3711382.html) | 140 EUR |
| SIM card | [sysmocom sysmoISIM-SJA5-S17](https://shop.sysmocom.de/sysmoISIM-SJA5-S17-SIM-USIM-ISIM-Card-10-pack-with-ADM-keys-S17-chip-for-SUCI-in-USIM/sysmoISIM-SJA5-S17-10p-adm), with its ADM keys (sold in packs of 10) | 8 EUR per card |
| SIM programmer | [USB SIM card reader and writer](https://www.aliexpress.com/item/32859517441.html) | 5 EUR |
| **Total** | | **498 EUR** |

<p align="center"><b>Table 2: The hardware and its cost, December 2026.</b></p>

The PC is a [GEEKOM A9 Max](https://www.geekom.de/geekom-a9-max-mini-pc/) mini PC with an AMD Ryzen AI 9 HX 470. OAI's
[LibreSDR tutorial](https://github.com/openairinterface/oai-cn5g-fed/blob/libresdr-tutorial/docs/DEPLOY_SA5G_LIBRESDR.md)
uses the same hardware, and describes the FPGA image the LibreSDR needs.

## 1. Create the configuration

The system runs with tutorial 3's folder: its `.env` and its `config`.

```bash
cd tutorials/end-to-end/11-mcx-over-ocudu-5g-android
cp ../03-mcx-over-oai-5g/.env.example ../03-mcx-over-oai-5g/.env
```

In `../03-mcx-over-oai-5g/.env`, set `HOST_IP` to this computer's address, and add `UHD_IMAGES=` with the folder of the
SDR's FPGA image. Then:

```bash
docker compose run --rm setup
```

This is tutorial 3's setup, and two additions (`5g/setup.py`): the activations of MCX Admin offer the P-CSCF
`192.168.72.140:5060`, and `client-a` takes the servers' media from `HOST_IP`.

## 2. Add the route from this computer to the COTS UE

```bash
(cd ../03-mcx-over-oai-5g && sudo ./host-network.sh add)
```

[Tutorial 3, step 3](../03-mcx-over-oai-5g/README.md#3-connect-this-computer-to-the-ue-pool) explains the route and the
NAT rules.

## 3. Start the 5G network and the OpenMCS servers

```bash
docker compose up -d
docker compose ps --format 'table {{.Name}}\t{{.Status}}'
```

The gains in `5g/gnb.ocudu.b200.n78.yaml` are for a phone within a metre or two of the antennas. The gNB logs a line
per second for each phone; if it shows `pusch_rsrp_db=ovl`, the phone overloads the receiver: lower `rx_gain`.

## 4. Register the SIM card in the 5G core and the SIP core

```bash
5g/load-sim.py --card-keys <key file> --card <ICCID>
```

This writes the card's subscription into the 5G core. The MC user's IMS subscription goes into the SIP core: create the
user in MCX Admin ([tutorial 1, steps 4 and 5](../01-mcx-over-wlan-android/README.md#4-open-mcx-admin)), here `alice`,
then give the card that user's SIP identity (`sip:<login>@mcx.test`):

```bash
../../../tools/load-card-keys.py --card-keys <key file> --card <ICCID> \
    --default-impu sip:alice@mcx.test --container openmcx-sip-db
```

Neither tool prints a key.

## 5. Connect the COTS UE to the 5G cell

1. Settings → Network → SIM → Access point names: add one with the name and APN `mcptt` and the **APN type
   `default,mcx`**, and select it. `mcx` alone is not enough: Android lets an app ask for a few APN types only, and
   `mcx` is not one of them. With `default`, the PDU session is the phone's normal data connection, which every app can use.
2. Turn Wi-Fi off. The phone shows 5G, and has an address of `12.1.1.0/24`.
3. Activate the app with the user's link or QR code from MCX Admin. Settings → Network and SIM in the app shows **IMS AKA
   with the card**.

## 6. Start a call and observe the QoS flow

Call the group `operations` on the phone; `client-a` joins. Let it talk:

```bash
docker cp <a 16 kHz mono 16-bit WAV file> openmcx-client-a:/tmp/talk.wav
docker exec openmcx-client-a mcx-client --config /config/client-a.json --command "ptt /tmp/talk.wav"
```

<p align="center"><img src="images/phone-call-5g.png" width="270" alt="The app during the group call Operations over 5G: Admin is talking, wait for the floor to be free, PTT Floor busy"></p>
<p align="center"><b>Figure 3: client-a (shown as Admin) talks in the group call.</b></p>

Then:

```bash
docker logs openmcx-mcptt-server 2>&1 | grep pcf_app_session          # the N5 request and its answer
docker logs openmcx-oai-smf 2>&1 | grep 'Add QoS flow'                # the packet filters of the flow
docker logs openmcx-gnb 2>&1 | grep 'apping'                          # the radio bearers
```

```
[SDAP    ] [I] ue=0 psi=5: Mapping QFI=1 DRB1 default_drb=true         the default flow, 5QI 69
[SDAP    ] [I] ue=0 psi=5: Mapping QFI=2 DRB2 default_drb=false        the call's flow, 5QI 65
[SDAP    ] [I] ue=0 psi=5: Unmapping DL QFI=2 DRB2                     the end of the call
```

The rule has three packet filters, each for one pair of ports: speech (RTP), its RTCP, and floor control. Everything else stays in the
default flow.

## 7. Analyse the packet capture

[`5qi65-call.pcapng.gz`](captures/5qi65-call.pcapng.gz) holds one group call with speech both ways: N5, N7, N4, N2 and the
speech on N3. Decode TCP port 8080 as HTTP2.

```mermaid
sequenceDiagram
    participant UE as COTS UE
    participant GNB as gNB (OCUDU)
    participant CN as AMF, SMF
    participant UPF
    participant PCF
    participant AS as MCPTT server
    AS->>PCF: N5 POST app-sessions: audio, 41 kbit/s, 3 flows (7)
    PCF->>CN: N7 SM policy update: PCC rule, 5QI 65, ARP 3 (39)
    CN->>UPF: N4 Session Modification: filters, QFI 2 (53)
    PCF-->>AS: 201 Created (65)
    CN->>GNB: N2 PDU Session Resource Modify Request: QFI 2, 5QI 65 (71)
    GNB->>UE: RRC reconfiguration: a new bearer, with the QoS rule (NAS)
    GNB-->>CN: N2 Modify Response (74)
    UE-->>CN: NAS PDU session modification complete (81)
    Note over UE,AS: speech and floor control on QFI 2
    AS->>PCF: N5 POST app-sessions/1/delete, at the end of the call (3834)
    CN->>GNB: N2 PDU Session Resource Modify Request: release of QFI 2 (3886)
```

<p align="center"><b>Figure 4: The QoS flow of a call, with the frame numbers of the capture.</b></p>

Useful display filters: `ngap.fiveQI == 65`, `pfcp.msg_type == 52`, and
`gtp.ext_hdr.pdu_ses_con.qos_flow_id == 2` (the call's packets on N3).

## 8. Stop the lab

```bash
docker compose down -v
(cd ../03-mcx-over-oai-5g && sudo ./host-network.sh remove)
rm -rf ../03-mcx-over-oai-5g/config      # only to start over at step 1
```

`down` deletes the N6 network and with it the route of step 2: run step 2 again before the next `up`.

On the phone, select the former access point name again and turn Wi-Fi on.

## How each component handles 5QI 65

| Part | What it does with the call's flow | Not covered |
|---|---|---|
| MCPTT server, PCF | Audio becomes a PCC rule with 5QI 65, ARP 3 and 41 kbit/s, guaranteed (GFBR) and at most (MFBR) | A PCF that stays unreachable for longer than about 8 s (see below) |
| SMF | One QoS rule with three packet filters: speech (RTP), RTCP and floor control | Several QoS rules for one flow |
| UPF | Downlink: puts only the packets that match the filters in QFI 2, all others in the default flow | It does not enforce the 41 kbit/s, and does not send the call's packets before others when it is overloaded itself |
| gNB (OCUDU) | A bearer of its own for QFI 2 (RLC UM: late speech is not sent again) about 40 ms after the core's request; served before the UE's default bearer in the downlink; removed at the end of the call | Several UEs that compete for the cell; refusing or pre-empting a flow (ARP) when the cell is full; whether the 41 kbit/s are guaranteed; handover |
| COTS UE (Moto G67) | Accepts the flow (its modem reports 5QI 65, 41 kbit/s both ways) and applies the packet filters itself: in the capture all speech packets it sends are on QFI 2; back to the default flow at the end of the call | Other UE models; the modem's inner priorities, which it does not show; its battery use |

<p align="center"><b>Table 3: 5QI 65 in each part of the system.</b></p>

The speech starts on the new bearer because the flow is set up before the first talker; only the first floor control packets of
the call are still on the default flow.

The UE takes one QoS rule with several filters. It refuses several rules with the same precedence (5GSM cause 83), so
the SMF must combine them.

### Known limitations

- **A PCF that does not recover in time.** The server sends a failed request again, four times within about 8 s
  ([POLICY.md](../../../docs/POLICY.md)). If the one at the start of the call still fails, or the PCF got it but its answer was
  lost, the whole call stays on the default flow. If the one at the end still fails, the 5QI 65 flow stays until the UE connects
  again. The server's log then shows `pcf_app_session_create_failed` or `pcf_app_session_delete_failed`.
- **Bit rates.** The UPF does not enforce the 41 kbit/s, and whether the gNB guarantees them was not tested.
- **Several UEs.** One UE was tested. Not tested: UEs that compete for the cell, a cell that refuses or pre-empts a flow
  (ARP), an emergency call that raises the priority, and handover.
- **Other services.** Only MCPTT speech was tested over this cell, not MCVideo or MCData.
- **Other gNBs.** The table is for the OCUDU gNB. The Duranta (OAI) gNB, `develop` of December 2026 (`b310a6b`), needs a patch
  and a default flow with 5QI 9: see [tutorial 12](../12-mcx-over-duranta-5g-android/README.md).

## Results: speech with and without 5QI 65 under load

In a group call, the UE was sent 150,000 UDP packets on the default flow at 80 Mbit/s, more than the cell carries
(58 Mbit/s), together with 300 speech packets (6 s) and 100 pings. Runs with and without 5QI 65 alternated, 10 of each, and
all sent the same numbers of packets. "Without" means that the MCPTT server's connection to the PCF was refused, so that the
speech stayed on the default flow. The speech's QoS flow was checked in each run at the N3 interface. The table shows the
average of the runs, with the lowest and highest run in brackets:

| Default flow | 5QI 65 | Speech received, of 300 | Speech delay | 95% of the speech within | Pings received, of 100 | Ping time | Other packets received |
|---|---|---|---|---|---|---|---|
| 5QI 69 | without | 194 (174 to 212) | 218 ms (216 to 221) | 260 ms | 70 (63 to 78) | 0.21 s | 69% |
| 5QI 69 | **with** | **299.8** (299 to 300) | **5.6 ms** (5.1 to 6.0) | 8.4 ms | 68 (43 to 87) | 0.21 s | 69% |
| 5QI 9 | without | 297 (278 to 300) | 824 ms (795 to 933) | 941 ms | 99 (96 to 100) | 0.82 s | 73% |
| 5QI 9 | **with** | **299.9** (299 to 300) | **5.2 ms** (4.8 to 5.4) | 7.0 ms | 100 (100 to 100) | 0.82 s | 74% |

<p align="center"><b>Table 4: Speech to the UE while the downlink is overloaded, December 2026.</b></p>

- **Speech delay** is the time from the N3 interface, between UPF and gNB, until the packet reaches the app on the UE. It
  covers the gNB, the radio and the UE, not the app's jitter buffer. The clocks of UE and computer were compared over USB
  before and after each run, to about 1 ms.
- The pings and the other packets are on the default flow in all runs: 5QI 65 does not protect them.
- With a 5QI 9 default flow less is lost, but all packets on it wait about four times as long.
- Without 5QI 65 the floor messages wait and get lost as well. In 3 of 13 runs with the 5QI 69 default flow the UE had to
  repeat its floor request after 1 s and sent less than its 300 speech packets. These runs, with their partners, are not in
  the table.
- The tutorial uses 5QI 69 for the default flow. It is set in two places that must agree: the PCF's policy
  (`../03-mcx-over-oai-5g/oai/policies`) and the SIM's subscription (`5g/load-sim.py`).

With the **uplink** full (27 Mbit/s from another app), the UE's own speech got through with and without 5QI 65: at most
one of 300 packets was lost, with gaps of at most 60 ms. The floor was granted after 47 and 61 ms with 5QI 65, and after 139 and
157 ms without.
