# Tutorial 12: MCX over a real 5G cell with a COTS UE (Duranta gNB, OAI 5G core)

[Tutorial 11](../11-mcx-over-ocudu-5g-android/README.md) with another gNB: **Duranta**, the RAN of OpenAirInterface (OAI),
so that core and RAN are both from OAI. The rest is the same: a **COTS UE** (Moto G67) with a programmable SIM card on an SDR
cell, **IMS AKA** from the card, and MCPTT speech on a QoS flow with **5QI 65** that the MCPTT server asks for over **N5**.

Duranta needs a patch for this. Without it, the UE loses its connection in the first call with 5QI 65
([what the gNB patch fixes](#what-the-gnb-patch-fixes)). The patch and a build script are in [`oai/ran/`](oai/ran/NOTICE).

<p align="center"><img src="images/architecture.svg" width="900" alt="Tutorial 12: the COTS UE with its SIM card on the patched Duranta gNB; through the UPF of the OAI 5G core it reaches the P-CSCF and the OpenMCS system; the MCPTT server asks the PCF for MCPTT QoS over N5; client-a is the call partner"></p>
<p align="center"><b>Figure 1: The COTS UE, the 5G cell, the 5G core and the OpenMCS system.</b></p>

<p align="center"><a href="images/setup.jpg"><img src="images/setup.jpg" width="900" alt="The setup on a desk: a mini PC with an OpenMCS sticker, a LibreSDR with four antennas, a Moto G67 with the app in a group call, a SIM card and a USB SIM card reader"></a></p>
<p align="center"><b>Figure 2: The hardware, the same as in tutorial 11: the PC with the OpenMCS Server (MCPTT, MCData, MCVideo), the 5G core, the Duranta gNB and the test MC client (<code>client-a</code>); the SDR; the phone; in front, the SIM card and its reader. The sticker, the labels and the picture on the phone's screen were added to the photo.</b></p>

| | Tutorial 11 | Tutorial 12 |
|---|---|---|
| gNB | OCUDU, its published image | Duranta, `develop` of December 2026 (`b310a6b`) with a patch, built by you |
| CPU | AVX-512 for that image | AVX2 |
| Default QoS flow | 5QI 69 | 5QI 9 ([why](#why-the-default-qos-flow-uses-5qi-9)) |
| 5G core, OpenMCS system, UE, SIM card, SDR | | the same |

<p align="center"><b>Table 1: The differences to tutorial 11.</b></p>

**Contents**

- [Prerequisites](#prerequisites)
- [Build the patched gNB image](#1-build-the-patched-gnb-image)
- [Create the configuration](#2-create-the-configuration)
- [Start the 5G network and the OpenMCS servers](#3-start-the-5g-network-and-the-openmcs-servers)
- [Register the SIM card and connect the COTS UE](#4-register-the-sim-card-and-connect-the-cots-ue)
- [Start a call and observe the QoS flow](#5-start-a-call-and-observe-the-qos-flow)
- [Stop the lab](#6-stop-the-lab)
- [What the gNB patch fixes](#what-the-gnb-patch-fixes)
- [Why the default QoS flow uses 5QI 9](#why-the-default-qos-flow-uses-5qi-9)
- [Results: speech with and without 5QI 65 under load](#results-speech-with-and-without-5qi-65-under-load)
- [Known limitations](#known-limitations)

## Prerequisites

The [hardware](../11-mcx-over-ocudu-5g-android/README.md#hardware-and-cost) and
[the rest of tutorial 11's list](../11-mcx-over-ocudu-5g-android/README.md#prerequisites), except AVX-512. Building the gNB
needs about 15 GB of free disk space. The systems of the other tutorials must be stopped: this one uses the same ports
and addresses.

## 1. Build the patched gNB image

```bash
cd tutorials/end-to-end/12-mcx-over-duranta-5g-android
oai/ran/build-images.sh
```

The script fetches Duranta at the commit the patch was made for, applies the patch and builds `oai-gnb:b310a6b-mcx` with
Duranta's own Dockerfiles. This takes about 20 minutes on a
computer with 24 threads.

## 2. Create the configuration

As in [tutorial 11, step 1](../11-mcx-over-ocudu-5g-android/README.md#1-create-the-configuration), with tutorial 3's folder:

```bash
cp ../03-mcx-over-oai-5g/.env.example ../03-mcx-over-oai-5g/.env
```

In `../03-mcx-over-oai-5g/.env`, set `HOST_IP` to this computer's address, and add `UHD_IMAGES=` with the folder of the
SDR's FPGA image. Then make the configuration, and connect this computer to the UE pool:

```bash
docker compose run --rm setup
(cd ../03-mcx-over-oai-5g && sudo ./host-network.sh add)
```

## 3. Start the 5G network and the OpenMCS servers

```bash
docker compose up -d
docker compose ps --format 'table {{.Name}}\t{{.Status}}'
docker logs openmcx-gnb 2>&1 | grep 'associated AMF'          # the gNB is connected to the core
```

`5g/gnb.duranta.b200.n78.conf` is Duranta's own configuration for this SDR and bandwidth, with this tutorial's PLMN,
frequency and addresses. Its gains are for the LibreSDR of tutorial 11, and for a phone within a metre or two of the
antennas. `att_tx` and `att_rx` are attenuations: a **smaller** number is **more** power. A USRP B210 has no amplifier behind
it and needs a smaller `att_tx` (Duranta's file has 14).

## 4. Register the SIM card and connect the COTS UE

The card's subscription in the 5G core, with **5QI 9** for the default flow:

```bash
../11-mcx-over-ocudu-5g-android/5g/load-sim.py --card-keys <key file> --card <ICCID> --default-5qi 9
```

The IMS subscription and the phone are as in tutorial 11:
[step 4](../11-mcx-over-ocudu-5g-android/README.md#4-register-the-sim-card-in-the-5g-core-and-the-sip-core) from "The MC user's IMS subscription"
on, and [step 5](../11-mcx-over-ocudu-5g-android/README.md#5-connect-the-cots-ue-to-the-5g-cell).

## 5. Start a call and observe the QoS flow

Call the group `operations` on the phone, and let `client-a` talk, as in
[tutorial 11, step 6](../11-mcx-over-ocudu-5g-android/README.md#6-start-a-call-and-observe-the-qos-flow). Then:

```bash
docker logs openmcx-mcptt-server 2>&1 | grep pcf_app_session                       # the N5 request and its answer
docker logs openmcx-gnb 2>&1 | grep -E 'created new DRB|removed DRB|removed QoS'   # the radio bearers
```

```
[NR_RRC] I UE 1: created new DRB 1 for QFI 1 (5QI 9)                    the default flow
[NR_RRC] I UE 1: created new DRB 2 for QFI 2 (5QI 65)                   the call's flow, on a bearer of its own
[NR_RRC] I UE 1: removed QoS flow with QFI=2                            the end of the call
[NR_RRC] I UE 1: removed DRB ID 2 for PDU session 1 (no remaining QoS flows mapped)
```

Each further call gets the next QoS flow number (QFI 3, 4, ...), again on DRB 2.

[`5qi65-call.pcapng.gz`](captures/5qi65-call.pcapng.gz) holds such a call with speech both ways: N5, N7, N4, N2 and the
speech on N3. Decode TCP port 8080 as HTTP2.

| Frames | Interface | Message |
|---|---|---|
| 4, 31 | N5 | The MCPTT server asks the PCF for the call's QoS; `201 Created` after 6 ms |
| 18 | N7 | PCF to SMF: the PCC rule with 5QI 65 |
| 24, 25 | N4 | SMF and UPF: the packet filters and QFI 2 |
| 34, 36 | N2 | PDU Session Resource Modify Request to the gNB, and its response 91 ms later, when the UE has the new bearer |
| 657, 682 | N5 | The end of the call |
| 684, 686 | N2 | Release of QFI 2 in the gNB and the UE |

<p align="center"><b>Table 2: The QoS flow of a call in the capture.</b></p>

## 6. Stop the lab

```bash
docker compose down -v
(cd ../03-mcx-over-oai-5g && sudo ./host-network.sh remove)
rm -rf ../03-mcx-over-oai-5g/config      # only to start over at step 2
```

On the phone, select the former access point name again and turn Wi-Fi on.

## What the gNB patch fixes

The core adds the call's QoS flow to the PDU session of a UE that is already connected (NGAP PDU Session Resource Modify
Request). At this point Duranta has three faults. The lost connection and the stop were seen on the air with `develop`
(`b310a6b`) and with the release `2026.w39`:

| Fault | What happens | The patch |
|---|---|---|
| The part of the gNB that ciphers user data (CU-UP) gets no key for the new bearer | The gNB sends the speech in clear, the UE expects it ciphered, and the UE loses the connection about 1 s after the first speech | Sends the algorithm and the key with the new bearer (E1) |
| At the end of the call the gNB reads the bearer after it removed it from its list | The gNB stops with an assertion | Reads it before |
| The released bearer is not released in the DU and in the UE | Both keep it | Releases it in both (F1, RRC `drb-ToReleaseList`) |

<p align="center"><b>Table 3: The faults and the patch.</b></p>

The faults do not show when the speech shares the bearer of the default flow (next section): no bearer is added or released.
The patch was not yet offered to the Duranta project.

## Why the default QoS flow uses 5QI 9

Duranta puts a new flow on a bearer that already carries flows it finds suitable. With tutorial 11's 5QI 69 for the default
flow, it puts the speech on **the bearer of the default flow**. The core still marks the speech with its own QoS flow, but
on the radio it waits behind all other data: 190 ms in the one call tested under load. With 5QI 9 for the default flow, the
speech gets a bearer of its own.

The 5QI of the default flow is set in two places that must agree: the PCF's policy (`5g/policies`) and the SIM's subscription
(`load-sim.py --default-5qi 9`).

## Results: speech with and without 5QI 65 under load

Measured as in [tutorial 11](../11-mcx-over-ocudu-5g-android/README.md#results-speech-with-and-without-5qi-65-under-load): in a group call, 300 speech
packets (6 s) each way, 100 pings, and UDP packets on the default flow. Runs with and without 5QI 65 alternated, with the same
number of packets sent to the UE. The averages, with the lowest and highest run in brackets:

| Load on the default flow | 5QI 65 | Runs | Speech to the UE, of 300 | Speech delay | 95% of the speech within | Speech from the UE, of 300 | Ping time |
|---|---|---|---|---|---|---|---|
| 150,000 packets at 80 Mbit/s | without | 10 | 300 | 201 ms (190 to 219) | 328 ms | 300 | 0.52 s |
| 150,000 packets at 80 Mbit/s | **with** | 10 | **300** | **4.5 ms** (3.8 to 5.5) | 5.9 ms | **300** | 0.52 s |
| 200,000 packets at 110 Mbit/s | without | 3 | 300 | 1.8 s (1.79 to 1.80) | 3.0 s | **0** | 3.0 s |
| 200,000 packets at 110 Mbit/s | **with** | 3 | **300** | **4.2 ms** (4.1 to 4.4) | 6.0 ms | **300** | 3.1 s |

<p align="center"><b>Table 4: Speech while the downlink is loaded, with the patched Duranta gNB, December 2026.</b></p>

- **80 Mbit/s** is the load of tutorial 11. This cell carries it without loss, but the packets queue. OCUDU's cell carries 58
  Mbit/s with its settings, so the two tables do not compare the gNBs under the same overload.
- At **110 Mbit/s** the cell is overloaded: 88% of the other packets arrived. Without 5QI 65 the UE sent no
  speech in any of the three runs: the floor messages wait in the same queue as the other packets.
- The speech from the UE took about 40 to 50 ms, with and without 5QI 65. In tutorial 11 it took about 14 ms.
- The pings are on the default flow in all runs: 5QI 65 does not protect them.

## Known limitations

- **Two flows on one bearer.** With a 5QI 69 default flow, 5QI 65 has no effect on the radio (see above).
- **Release of a flow on a shared bearer.** The patch releases a bearer with its last flow. A flow that leaves a
  bearer other flows still use is not unmapped in the UE.
- **Everything in [tutorial 11's list](../11-mcx-over-ocudu-5g-android/README.md#known-limitations)** except its last point: a PCF that
  does not recover in time, bit rates, MCVideo and MCData. [Tutorial 13](../13-two-phones-dispatcher-5g/README.md) has two UEs.
