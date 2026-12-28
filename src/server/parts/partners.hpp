//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems an MC server is interconnected with (TS 23.280 clause 10.14, TS 23.379 clause 10.7.2.3), from
// the configuration "<service>.interconnection", for the MCPTT, MCVideo and MCData servers. A partner's server is a peer (peers.hpp) of another MC system: it
// controls the calls its own system originates and the groups homed there, and it speaks for the users of its own
// domain only.
//
// Specifications: TS 23.280 V19.10.1 (Rel-19), TS 24.379 V19.7.0 (Rel-19), RFC 3261.
#pragma once

#include "parts/peers.hpp"

#include <optional>
#include <string>

namespace mcx {
//------------------------------------------------------------------------------
// Helper: the domain (host part, in lower case) of a SIP URI; empty for another URI.
std::string uri_domain(const std::string &uri);

//------------------------------------------------------------------------------
// The partners of "interconnection": {"partners": {domain: {"host", "service_uri", "port", "media_host", "spk" (as a
// peer's), "advertise": this server's media address towards the partner, "kms_uri": the KMS of its users,
// "user_policy": what the partner's users may do here, in the form of a user profile}}}, keyed by the partner's domain
// in lower case. own_domain: this system's, which no partner has.
PeerMap configured_partners(const Json &interconnection, const std::string &own_domain, bool disable_tls,
                            Service service = Service::mcptt);

//------------------------------------------------------------------------------
// The user profile a partner's user has here, before the configured "user_policy" says less: the partner has checked its
// user's own profile, which this system cannot read. MCPTT and MCVideo: in the form of an MCPTT user profile; MCData: of
// the "mcdata" object of a user.
Json partner_user_policy(Service service);

//------------------------------------------------------------------------------
// The partner whose domain an MC service ID or MC service group ID has; empty for none.
std::string partner_of(const PeerMap &peers, const std::string &id);

//------------------------------------------------------------------------------
// Whether a partner may send this request, which starts a dialog or a transaction of its own (not one within a dialog
// known here): it asserts the partner's PSI (P-Asserted-Identity, asserted) and speaks for a user of the partner's own
// domain (<mcptt-calling-user-id>, calling_user), unless it is of a group homed there (<mcptt-calling-group-id>, calling_group), whose members may
// be of any system. A regroup request between functions (regroup_request) copies the MC service information of the user
// who asked, of either system (TS 24.379 clause 16.2.3.2 step 5): what it may do follows from who controls the regroup.
// Returns the reason of a refusal, or nothing.
std::optional<std::string> partner_request_refusal(const ServicePeer &partner, const std::string &asserted,
                                                   const std::string &calling_user, const std::string &calling_group,
                                                   bool of_regroup = false);

//------------------------------------------------------------------------------
// Whether the request is a SIP MESSAGE with the regroup body of the service (TS 24.379 clause 16).
bool regroup_request(const SipMessage &message, const ServiceProfile &service);

//------------------------------------------------------------------------------
// This server's media address towards a partner: the configured one, else the local address the host uses to reach the
// partner; empty when neither is known.
std::string partner_media_address(const ServicePeer &partner);
} // namespace mcx
