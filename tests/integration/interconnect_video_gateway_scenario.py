#!/usr/bin/env python3
#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""The MCVideo gateway servers between two interconnected systems (tools/interconnect-lab.py prepare --gateways
--mcvideo ...), as interconnect_gateway_scenario.py checks those of MCPTT: who may reach a gateway, the local policy of
each side, and the topology hiding.

Specifications: TS 24.281 V19.6.0 clause 6.9, TS 33.180 V19.4.0 clause 11.1.3 (Rel-19).
"""

from interconnect_gateway_scenario import checks
from interconnect_lab import InterconnectVideoLab
from interconnect_video_private_scenario import private


# ------------------------------------------------------------------------------
def call(lab, label):
    """A private call from alice to bob and one from bob to alice, each with video both ways."""
    private(lab, label, 'alice', 'bob', 'auto')
    private(lab, label, 'bob', 'alice', 'auto')


# ------------------------------------------------------------------------------
def refused(lab, label, code, warning):
    """A private call of alice to bob is refused so."""
    lab.refused(label, 'alice', f'mcvideo-private {lab.ids["bob"]} auto', code, warning)


# ------------------------------------------------------------------------------
def body(lab):
    """The checks in order."""
    lab.ready()
    checks(lab, 'IVW', call, refused)


if __name__ == '__main__':
    InterconnectVideoLab('interconnect-video-gateway', __doc__).run(body)
