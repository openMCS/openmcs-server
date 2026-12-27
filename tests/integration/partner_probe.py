#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

"""One SIP MESSAGE to a partner's MCPTT server over mutual TLS, for interconnect_private_scenario.py: the request as JSON
on the standard input (host, certificate, target, asserted, calling, called), the final status code on the standard output.

Specifications: RFC 3261, RFC 3325, TS 24.379 V19.7.0 annex F.1 (Rel-19).
"""

import json
import secrets
import socket
import ssl
import sys

request = json.load(sys.stdin)
info = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<mcpttinfo xmlns="urn:3gpp:ns:mcpttInfo:1.0"><mcptt-Params>'
    f'<mcptt-request-uri type="Normal"><mcpttURI>{request["called"]}</mcpttURI></mcptt-request-uri>'
    f'<mcptt-calling-user-id type="Normal"><mcpttURI>{request["calling"]}</mcpttURI></mcptt-calling-user-id>'
    '</mcptt-Params></mcpttinfo>'
)
context = ssl.create_default_context(cafile='/tls/ca-partners.crt')
context.load_cert_chain(f'/tls/{request["certificate"]}.crt', f'/tls/{request["certificate"]}.key')
with socket.create_connection((request['host'], 5061), timeout=10) as plain:
    local = plain.getsockname()
    with context.wrap_socket(plain, server_hostname=request['host']) as connection:
        message = '\r\n'.join([
            f'MESSAGE {request["target"]} SIP/2.0',
            f'Via: SIP/2.0/TLS {local[0]}:{local[1]};branch=z9hG4bK{secrets.token_hex(8)};rport',
            'Max-Forwards: 70',
            f'From: <{request["asserted"]}>;tag={secrets.token_hex(4)}',
            f'To: <{request["target"]}>',
            f'Call-ID: {secrets.token_hex(12)}',
            'CSeq: 1 MESSAGE',
            f'P-Asserted-Identity: <{request["asserted"]}>',
            'P-Asserted-Service: urn:urn-7:3gpp-service.ims.icsi.mcptt',
            'Accept-Contact: *;+g.3gpp.mcptt;require;explicit',
            'Content-Type: application/vnd.3gpp.mcptt-info+xml',
            f'Content-Length: {len(info)}',
            '', info])  # fmt: skip
        connection.sendall(message.encode())
        received = b''
        while True:
            part = connection.recv(4096)
            if not part:
                raise SystemExit('the connection was closed without a final answer')
            received += part
            line = received.split(b'\r\n', 1)[0].decode()
            if b'\r\n\r\n' in received and int(line.split()[1]) >= 200:
                print(line.split()[1])
                break
