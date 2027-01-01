# Tutorial 13: Two COTS UEs and a dispatcher on a real 5G cell (Duranta gNB, OAI 5G core)

This tutorial extends [tutorial 12](../12-mcx-over-duranta-5g-android/README.md) from one COTS UE to two. **Alice** and **Bob** each
use a COTS UE with its own SIM card on the same 5G cell, and a **dispatcher** uses the browser. In a group call the MCPTT server
requests QoS from the PCF for each UE, so Alice and Bob each get **their own QoS flow with 5QI 65** on their own radio bearer.
The tutorial also tests private calls, messages, video and location between the three.

<p align="center"><img src="images/architecture.svg" width="900" alt="Tutorial 13: Alice's and Bob's COTS UEs with their SIM cards on the patched Duranta gNB; through the UPF of the OAI 5G core they reach the P-CSCF and the OpenMCS system; the dispatcher position runs beside the system; the MCPTT server asks the PCF for MCPTT QoS over N5 for each UE"></p>
<p align="center"><b>Figure 1: Two COTS UEs on the 5G cell, and the dispatcher on the computer's network.</b></p>

<p align="center"><img src="images/call-dispatcher.png" width="100%" alt="The dispatcher's window: on the left the group Operations, Bob is talking, Floor busy, and the recent talkers; in the middle a street map of central Berlin with the markers Alice and Bob, and below it the tab Location with both positions; on the right alerts, missed calls and monitored groups"></p>
<p align="center"><b>Figure 2: Dispatcher window. Bob has the floor and is speaking; the map shows both COTS UEs (example positions).</b></p>

<p align="center"><a href="images/setup.jpg"><img src="images/setup.jpg" width="900" alt="The setup on a desk: a mini PC with an OpenMCS sticker, a SIM card and a USB SIM card reader, Alice's Moto G67, a LibreSDR with four antennas, and Bob's Xiaomi 11 Lite NE; both phones are in the group call"></a></p>
<p align="center"><b>Figure 3: Setup with the PC, SIM card and card reader, COTS UE of Alice, SDR and COTS UE of Bob.</b></p>

| Client | Where it runs | Access | Sign-in to the SIP core | QoS |
|---|---|---|---|---|
| Alice | Moto G67 (Android 16) | 5G cell | IMS AKA with the SIM card | 5QI 65 for its speech |
| Bob | Xiaomi 11 Lite NE (Android 13) | 5G cell | IMS AKA with the SIM card | 5QI 65 for its speech |
| Dispatcher | A browser on this computer | The computer's own network | SIP digest over TLS | None: it is not on the 5G cell |

<p align="center"><b>Table 1: The three clients.</b></p>

**Contents**

- [Prerequisites](#prerequisites)
- [Build and configure the gNB](#1-build-and-configure-the-gnb)
- [Start the 5G network and the OpenMCS servers](#2-start-the-5g-network-and-the-openmcs-servers)
- [Create the users in MCX Admin](#3-create-the-users-in-mcx-admin)
- [Prepare the SIM cards](#4-prepare-the-sim-cards)
- [Connect the COTS UEs to the 5G cell](#5-connect-the-cots-ues-to-the-5g-cell)
- [Activate the dispatcher client](#6-activate-the-dispatcher-client)
- [Start a call and observe the QoS flows](#7-start-a-call-and-observe-the-qos-flows)
- [Test messages, private calls, video and location](#8-test-messages-private-calls-video-and-location)
- [Stop the lab](#9-stop-the-lab)
- [Results: speech on an overloaded cell](#results-speech-on-an-overloaded-cell)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)

## Prerequisites

The hardware and software of [tutorial 12](../12-mcx-over-duranta-5g-android/README.md#prerequisites), and:

- **a second COTS UE** that supports 5G standalone in band n78. Both UEs need the `develop` build of the OpenMCS app;
- **a second programmable SIM card**. The [pack used in tutorial 11](../11-mcx-over-ocudu-5g-android/README.md#hardware-and-cost) contains 10;
- **a browser on this computer**, with a microphone and a speaker or headset, for the dispatcher. Port 8080 must be free.

## 1. Build and configure the gNB

1. Build the patched gNB image as in [tutorial 12, step 1](../12-mcx-over-duranta-5g-android/README.md#1-build-the-patched-gnb-image).
2. Set `HOST_IP` and `UHD_IMAGES` in tutorial 3's `.env` file, as in
   [tutorial 12, step 2](../12-mcx-over-duranta-5g-android/README.md#2-create-the-configuration).
3. Create the configuration of this tutorial, and add the route from this computer to the UEs (`12.1.1.0/24`):

```bash
cd tutorials/end-to-end/13-two-phones-dispatcher-5g
docker compose run --rm setup
(cd ../03-mcx-over-oai-5g && sudo ./host-network.sh add)
```

## 2. Start the 5G network and the OpenMCS servers

```bash
docker compose up -d
docker compose ps --format 'table {{.Name}}\t{{.Status}}'
docker logs openmcx-gnb 2>&1 | grep 'associated AMF'          # the gNB is connected to the core
```

These commands start the OAI 5G core, the Duranta gNB, the OpenMCS servers, and the dispatcher client of
[tutorial 2](../02-dispatcher-with-android/README.md). Every container must be `healthy` or `Up`, and the last command must print
one line.

## 3. Create the users in MCX Admin

In MCX Admin (`https://HOST_IP:8446/`), as in [tutorial 1, step 5](../01-mcx-over-wlan-android/README.md#5-create-the-users),
create three users in the group `sip:operations@mcx.test`, with **MCData** and **MCVideo** ticked, and set their passwords:

| Login | Template |
|---|---|
| `alice` | `phone-user` |
| `bob` | `phone-user` |
| `dispatcher` | `dispatcher` |

## 4. Prepare the SIM cards

**Write the SIM cards.** The OpenMCS app can use IMS AKA only if the card holds the following two items. Put each card in the card
reader and check both before you insert it in the UE:

1. **The access rule that lets the app use the card** ([tutorial 10](../10-openmcx-ue-conformance-check/README.md#giving-the-app-carrier-privileges)).
2. **The IMS identities in the ISIM application (IMPI, IMPU and domain).** Some cards are delivered without them. Read the IMPI in
   `pySim-shell`:

   ```text
   select ADF.ISIM
   select EF.IMPI
   read_binary_decoded
   ```

   If `nai` is `null`, write all three, with the IMSI of this card:

   ```text
   verify_adm <ADM1>
   select ADF.ISIM
   select EF.IMPI
   update_binary_decoded '{"nai": "<IMSI>@mcx.test"}'
   select EF.DOMAIN
   update_binary_decoded '{"domain": "mcx.test"}'
   select EF.IMPU
   update_record_decoded 1 '{"impu": "sip:<IMSI>@mcx.test"}'
   ```

**Register the SIM cards in the network.** These commands add each card to the 5G core (subscription for the DNN `mcptt`) and to the
SIP core (keys, and the SIP identity of Alice or Bob):

```bash
KEYS=<key file>
for card in <ICCID of Alice's card>:alice <ICCID of Bob's card>:bob; do
  ../11-mcx-over-ocudu-5g-android/5g/load-sim.py --card-keys $KEYS --card ${card%:*} --default-5qi 9
  ../../../tools/load-card-keys.py --card-keys $KEYS --card ${card%:*} \
      --default-impu sip:${card#*:}@mcx.test --container openmcx-sip-db
done
```

## 5. Connect the COTS UEs to the 5G cell

On each COTS UE:

1. Settings → SIM → Access point names: add an access point with the name and APN `mcptt`, the **APN type
   `default`** (or `default,mcx`) and the **APN protocol `IPv4`**. Save it and select it. Some phones preset `IPv4/IPv6`, which
   this 5G core refuses.
2. Turn mobile data on and Wi-Fi off. The Xiaomi also has a separate switch for 5G standalone, which must be on. The status bar
   shows 5G, and the UE gets an IP address from `12.1.1.0/24`.
3. Scan the user's QR code from MCX Admin with the OpenMCS app. In the app, Settings → Network and SIM must show **IMS AKA with
   the card**.

Check that the gNB created a default bearer (5QI 9) for each UE:

```bash
docker logs openmcx-gnb 2>&1 | grep 'created new DRB 1'
```

```
[NR_RRC] I UE 1: created new DRB 1 for QFI 1 (5QI 9)
[NR_RRC] I UE 2: created new DRB 1 for QFI 1 (5QI 9)
```

## 6. Activate the dispatcher client

Open **http://localhost:8080/** on this computer, and activate the user `dispatcher` with the activation link from
MCX Admin, as in [tutorial 2, step 4](../02-dispatcher-with-android/README.md#4-activate-the-position). The header must show
**registered, affiliated**.

## 7. Start a call and observe the QoS flows

1. In the dispatcher window, choose **Group call**. The COTS UEs of Alice and Bob join automatically. The test client `client-a`
   of tutorial 12 also joins, and is shown as Admin.
2. Hold **PTT** on a COTS UE, or **Push to Talk** in the dispatcher window, to request the floor and speak. The other clients show
   the name of the speaker and play the speech (Figures 2 and 4).

<p align="center"><img src="images/call-phones.png" width="620" alt="Left, Alice's phone: Bob is talking, wait for the floor to be free, PTT Floor busy. Right, Bob's phone: You are talking, PTT Release to stop. Both status bars show 5G and the signal"></p>
<p align="center"><b>Figure 4: COTS UEs of Alice (left) and Bob (right). Bob has the floor and is speaking.</b></p>

The MCPTT server sends one QoS request to the PCF for each UE, and the gNB creates one 5QI 65 bearer for each UE. When the call
ends, both bearers are removed. Check this in the logs:

```bash
docker logs openmcx-mcptt-server 2>&1 | grep pcf_app_session
docker logs openmcx-gnb 2>&1 | grep -E '5QI 65|removed DRB'
```

```
{"app_session_id":"15",...,"event":"pcf_app_session_created","status":201,"user_id":"sip:alice.mcptt@mcx.test"}
{"app_session_id":"16",...,"event":"pcf_app_session_created","status":201,"user_id":"sip:bob.mcptt@mcx.test"}
...
[NR_RRC] I UE 2: created new DRB 2 for QFI 10 (5QI 65)                  Alice
[NR_RRC] I UE 16: created new DRB 2 for QFI 8 (5QI 65)                  Bob
[NR_RRC] I UE 2: removed DRB ID 2 for PDU session 6 (no remaining QoS flows mapped)
[NR_RRC] I UE 16: removed DRB ID 2 for PDU session 1 (no remaining QoS flows mapped)
```

The core assigns a new QFI for each call, so the QFI differs from call to call and can differ between the two UEs.

[`three-users-call.pcapng.gz`](captures/three-users-call.pcapng.gz) is a capture of such a call. It contains
N5, N7, N4 and N2, and the speech and floor control on N3. In Wireshark, decode TCP port 8080 as HTTP2.

| Frames | Interface | Message |
|---|---|---|
| 1, 48 | N5 | The MCPTT server requests QoS from the PCF for Alice, and 20 ms later for Bob |
| 47, 92 | N2 | PDU Session Resource Modify Request to the gNB, one for each UE |
| 96, 160 | N2 | PDU Session Resource Modify Response from the gNB: both UEs have their 5QI 65 bearer 103 ms after the first request |
| 985, 986 | N3 | Floor Request from Alice, and Floor Granted from the MCPTT server |
| 1745, 1746 | N3 | Floor Request from Bob, and Floor Granted |
| 2481, 2529 | N5 | The MCPTT server releases the QoS at the end of the call, for Alice and for Bob |

<p align="center"><b>Table 2: The two QoS flows of a call in the capture.</b></p>

The filter `gtp.ext_hdr.pdu_ses_con.qos_flow_id == 10` shows Alice's flow, `== 8` Bob's. The packets to and
from the dispatcher are not in the capture, because the dispatcher is not connected through the 5G core.

## 8. Test messages, private calls, video and location

- **Message**: open the tab **Message** in the app, or **Messages** in the dispatcher window, and send a text to one user or to the
  group.
- **Private call**: under **Private call** in the dispatcher window, enter `sip:alice.mcptt@mcx.test` and choose **Call**.
- **Video**: open the tab **Video** in the app and start a video call to the group or to one user. The dispatcher receives the
  video of group calls, but cannot send video.
- **Location**: first allow the dispatcher to request locations: in MCX Admin, open **Templates**, `dispatcher`, **Edit**, and add
  `"location": {"request": true}` to the rights. On both COTS UEs, give the app Android's location permission. Then open the tab
  **Location** in the dispatcher window, enter `sip:alice.mcptt@mcx.test sip:bob.mcptt@mcx.test` and choose **Locate**. Both UEs
  appear on the map.

By default the map has no streets, only a grid and a scale. For the street map and the Berlin time of Figure 2, add
these lines after `--outbox /data/outbox` in
[tutorial 2's compose file](../02-dispatcher-with-android/docker-compose-dispatcher.yaml), at the same indentation. Then run
`docker compose up -d dispatcher` and sign in again:

```yaml
        --time-zone Europe/Berlin --place "Berlin, Germany"
        --map-tiles https://tile.openstreetmap.org/{z}/{x}/{y}.png
        --map-attribution "© OpenStreetMap contributors"
```

With these lines, the browser loads the map from the public OpenStreetMap server, which can therefore see which area you look at. For
real operations, use your own map server.

Results of these tests on 31 December 2026:

| Test | Result |
|---|---|
| Group call started by the dispatcher, all three talk for 6 s | No packet lost: each client received all speech packets of the others (300 from each UE) |
| Private call from the dispatcher to Alice, Alice talks | 300 of 300 speech packets received |
| Message from the dispatcher to Alice, to Bob and to the group | All received; delivery reports received for the two one-to-one messages |
| Message from Alice and from Bob to the dispatcher, to each other and to the group | All received |
| Group video, 6 s from Alice, then from Bob | All video frames received by the other UE and by the dispatcher (83 and 82) |
| Location of Alice and Bob requested by the dispatcher | Both received and shown on the map (example positions, set in the app for the test) |
| Private video call between Alice and Bob, both ways | All video frames received (84 and 91) |

<p align="center"><b>Table 3: Test results with Alice, Bob and the dispatcher.</b></p>

Video and messages use the default QoS flow (5QI 9), because only the MCPTT server requests QoS in this setup.

## 9. Stop the lab

```bash
docker compose down -v
(cd ../03-mcx-over-oai-5g && sudo ./host-network.sh remove)
rm -rf ../03-mcx-over-oai-5g/config      # optional: deletes the configuration; step 1 creates a new one
```

On both COTS UEs, select the previous access point again and turn Wi-Fi on.

## Results: speech on an overloaded cell

During a group call, UDP packets were sent to the COTS UEs on the default flow for 27 s, at a higher rate than the cell can carry:
110 Mbit/s to Bob only, or 55 Mbit/s to each UE. The dispatcher, Alice and Bob then spoke for 6 s each, one after the other.
Each case was measured in three calls, with and without 5QI 65.

| Load | Measured | Without 5QI 65 | With 5QI 65 |
|---|---|---|---|
| 110 Mbit/s to Bob | Delay of speech to Bob: dispatcher / Alice | 3.6 s / 6.3 s | **17 ms / 15 ms** |
| | Speech packets received by Bob: dispatcher / Alice | 942 of 944 / 179 of 900 | **941 of 945 / 893 of 900** |
| | Delay of speech from the dispatcher to Alice | 4.4 ms | 4.8 ms |
| | Bob can get the floor | **in 0 of 3 calls** | **in 3 of 3 calls** |
| | Throughput of the other traffic to Bob | 61.7 Mbit/s | 61.6 Mbit/s |
| 55 Mbit/s to each UE | Delay of speech from the dispatcher: to Alice / Bob | 2.5 s / 3.3 s | **4.3 ms / 13 ms** |
| | Alice / Bob can get the floor | **in 0 / 0 of 3 calls** | **in 3 / 3 of 3 calls** |
| | Throughput of the other traffic to Alice / Bob | 36.0 / 31.8 Mbit/s | 36.1 / 31.9 Mbit/s |

<p align="center"><b>Table 4: Speech on an overloaded cell, mean values of three calls, 1 January 2027.</b></p>

The delay is the time from the N3 interface of the gNB to the OpenMCS app, for the packets that arrived. The apps were built with
a log line for each speech packet, and the clock of each UE was compared with the computer's clock over USB.

- **Without 5QI 65, a UE that is overloaded cannot speak.** The Floor Granted message waits in the gNB behind the other packets for
  several seconds, and the app stops waiting for it.
- **With 5QI 65, every UE can speak, and the throughput of the other traffic does not change.**
- **On an empty cell 5QI 65 makes no difference.** The speech delay was 4 to 6 ms in one call with and one call without it.
- **Some speech packets to Bob are late or lost even with 5QI 65.** Half of them arrive within about 7 ms, but the slowest take up to
  0.17 s, and 18 of 3690 were lost (0.5 %). Alice lost none. The cause was not examined.
- **5QI 65 does not protect SIP signalling**, which uses the default flow. If a new call starts while the release of the previous call
  is still waiting in the gNB, the call setup can fail after 5 s (`408`). Calls that started this way are not in the table.

## Troubleshooting

| Problem | Cause | Solution |
|---|---|---|
| The UE gets no IP address; the SMF log shows `unknown requested DNN mcptt` | The access point asks for `IPv4/IPv6`; the core's DNN is IPv4 only | Set the APN protocol to IPv4 |
| The UE gets no IP address; the AMF log shows a DNN other than `mcptt` | The APN field is wrong, or the change was not saved | Set the APN to `mcptt`, save the access point and select it |
| The UE has no service for several minutes after a SIM card change | The UE searches all bands and technologies first | Set the preferred network type to 5G only, if the UE has this setting, and check that mobile data is on |
| The app shows `no card with carrier privileges` | The card has no access rule for the app, or the UE did not read the rule at start | Check the access rule (step 4). If it is correct, restart the UE |
| The app shows `no identities on the card's ISIM` | The IMS identities on the card are empty | Write the IMS identities (step 4) |
| The app cannot reach the P-CSCF although the UE has an IP address | The 5G core still uses the PDU session from before the SIM card was removed | Turn airplane mode on and off |
| **Locate** in the dispatcher window fails with `403` | The dispatcher has no right to request locations | Add the right to the template (step 8) |
| The dispatcher is signed out automatically | The dispatcher window was closed for 2 minutes | Sign in again and keep the window open |
| A UE appears in the call under a second name | The app was used before by another user, who is still registered and in the group | Remove that user from the group, or suspend the user in MCX Admin |

<p align="center"><b>Table 5: Problems found during these tests, and their solutions.</b></p>

## Known limitations

- **No QoS for SIP signalling, video and messages.** Only speech and floor control use the 5QI 65 flow. All other traffic uses the
  default flow, so a call setup can fail on an overloaded cell (see the results above).
