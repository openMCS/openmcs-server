//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The peers of an MC server: the other participating and controlling servers of its own MC system (TS 23.379 clause
// 7.5.2.4 over MCPTT-3), from the configuration: their addresses, route, PSI and the Signalling Protection Key shared
// with them (TS 33.180 clause 5.5). Used by the MCPTT and MCVideo servers (McServer), which can run as a split of a
// participating and a controlling function.
//
// Specifications: TS 23.379 V19.11.0 (Rel-19), TS 33.180 V19.4.0 (Rel-19), RFC 3261.
#pragma once

#include "mcx/keying.hpp"
#include "mcx/protected_call.hpp"
#include "mcx/runtime.hpp"
#include "mcx/sip.hpp"

#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace mcx {
//------------------------------------------------------------------------------
// A configured peer. Every configured peer is trusted: its requests are accepted by source address.
struct ServicePeer {
  // host: its SIP host; route: the Route towards it; service_uri: its PSI. media_host: its media address when it
  // differs from its SIP host (a server on several networks).
  std::string host, media_host, route, service_uri;
  // A controlling server of this system.
  bool controlling = false;
  // TS 33.180 clauses 5.5 and 9.4.5: the SPK as the KFC of the floor and media control between the two servers.
  std::shared_ptr<ProtectedCall> spk;
  // TS 33.180 clauses 5.5 and 11.1.3: the SPK of the signalling bodies and XML exchanged with the peer (the XPK).
  std::optional<keying::KeyMessage> spk_key;
  // An interworking function (TS 23.283, TS 29.379): the MC service ID under which it is a member of this system's
  // groups and affiliates to them on behalf of the users it serves (TS 100 392-19-1 clause 9.2.1 NOTES 3 and 5: the
  // users need not be members or affiliated themselves). It takes the groups' GMKs too (TS 29.380 clause 13.1). Empty
  // for an MC server.
  std::string group_member;
  // The server of a partner MC system (parts/partners.hpp): the partner's domain, empty for a server of this system;
  // this server's media address towards it, when configured; the KMS of its users, when configured (TS 33.180 clause
  // 5.2.8); and what the partner's users may do here.
  std::string domain, advertise, kms_uri;
  Json user_policy = Json::object();
  // Ad hoc group calls by criteria (TS 24.379 clauses 17.4.6.1 and 17.3.6.1): the partner is asked for its users, and
  // answered, also when the criteria name no group of the asked system that both share.
  bool adhoc_criteria = false;
  // The mutual aid relationship of TS 24.379 clauses 10.1.1.5.2.2 steps 4 and 5 and 10.1.1.5.2.3 step 3: whether the
  // partner may regroup groups of this system. groups: this server joins its call as their non-controlling function;
  // trusted: it names the affiliated members of a group both systems share, whom the partner invites itself.
  enum class MutualAid { none, groups, trusted } mutual_aid = MutualAid::none;
};

using PeerMap = std::map<std::string, ServicePeer>;

//------------------------------------------------------------------------------
// TS 33.180 clause 5.5: an SPK provisioned in the configuration ({"id", "key", "rand"}, hex), with purpose tag 3 in
// its SPK-ID; it is active from now with no expiry of its own, named after the peer.
keying::KeyMessage configured_spk(const Json &spk, const std::string &name);

//------------------------------------------------------------------------------
// A peer from the configuration's "servers" entry; mcvideo: of an MCVideo server (the CS-ID under the SPK).
ServicePeer configured_peer(const std::string &name, const Json &entry, bool disable_tls, bool mcvideo = false);

//------------------------------------------------------------------------------
// Helper: the IPv4 address a host name resolves to, or empty when it does not resolve.
std::string address_of(const std::string &host);

//------------------------------------------------------------------------------
// Helper: the configured peer whose SIP host or media host has the address; empty for none.
std::string peer_at(const PeerMap &peers, const std::string &address);

//------------------------------------------------------------------------------
// The same for a message with the P-Asserted-Identity (its header field value): the partner systems behind one MCPTT
// gateway server (TS 24.379 clause 6.8) have its address in common, and each is asserted by a URI of its own. An
// identity of none of them gives the first at the address, whose identity checks then refuse the message.
std::string peer_at(const PeerMap &peers, const std::string &address, std::string_view asserted);

//------------------------------------------------------------------------------
// Helper: whether a media description came from the peer's media address.
bool peer_media(const ServicePeer &peer, const std::string &address);

//------------------------------------------------------------------------------
// RFC 3261 section 8.1.2: the header fields with a loose Route towards the peer added.
std::vector<SipHeader> peer_route(const PeerMap &peers, const std::string &peer, std::vector<SipHeader> headers);

//------------------------------------------------------------------------------
// TS 24.379 clause 10.1.1.4.1.1 NOTE 4: the participating servers of users from the configuration ({MC service ID:
// peer name}); a name that is not a configured peer is refused.
std::map<std::string, std::string> configured_peer_users(const Json &servers, const PeerMap &peers);

//------------------------------------------------------------------------------
// TS 24.379 clause 17.4.2.1.1 step 2 f) (TS 24.281 clause 22.4.2.1.1): the controlling function's SIP MESSAGE that
// tells the initiator of an ad hoc group call, in <mcptt-calling-user-id>, that the user in <mcptt-request-uri> has
// migrated: <forwarding-reason> "migrated" with a <forwarding-target-id>. A private call forwarding request has a
// <request-type> besides.
bool adhoc_redirection(const McpttInfo &info);

//------------------------------------------------------------------------------
// TS 24.379 clauses 10.1.1.4.1.1 step 2, 6.3.3.1.7 step 2 and 6.3.3.1.11 step 4 at the terminating participating
// function: the MC service ID in <mcptt-request-uri> (info) of an INVITE or MESSAGE that a peer's controlling function
// sent to this function's PSI (own_psi); empty when the request is not one. An INVITE of a controlling function has a
// focus Contact (clause 6.3.3.1.2 step 1); one without it is still taken (to be refused 403 with warning 104) at a
// server that does not control calls, or for a group call. A request a peer's participating function passes on to a
// controlling function names its own user in <mcptt-calling-user-id> (clause 6.3.2.1.3): when this server controls
// calls (controls), a MESSAGE whose calling user the peer serves (served_by_peer) and that has a resource list, in which
// a user's request names the other user, is not one. An ad hoc group call's redirection (adhoc_redirection) is for the
// user in <mcptt-calling-user-id>.
std::string psi_request_user(const SipMessage &message, const McpttInfo &info, const std::string &own_psi,
                             const ServicePeer &peer, bool controls, bool served_by_peer);

//------------------------------------------------------------------------------
// TS 24.379 and TS 24.281 clause 6.3.2.2.5.2 step 1 at the terminating participating function: whether the
// controlling function's INVITE asks automatic commencement: a) Priv-Answer-Mode "Auto"; b) no Answer-Mode or
// Priv-Answer-Mode and the client's Answer-Mode Indication (cached, "Auto" or "Manual", empty when unknown) is
// "auto-answer"; c) Answer-Mode "Auto" and that indication "auto-answer". The header field values are as received.
bool automatic_commencement(std::string_view answer_mode, std::string_view priv_answer_mode,
                            std::string_view client_mode);
} // namespace mcx
