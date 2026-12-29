//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems of an MC server (partners.hpp).
//
// Specifications: TS 23.280 V19.10.1 (Rel-19), TS 24.379 V19.7.0 (Rel-19), RFC 3261.

#include "parts/partners.hpp"

#include <algorithm>
#include <arpa/inet.h>
#include <cctype>
#include <netinet/in.h>
#include <stdexcept>
#include <sys/socket.h>
#include <unistd.h>

namespace mcx {

//------------------------------------------------------------------------------
// Helper: a text in lower case (RFC 3261 section 19.1.4: the host of a URI is compared without case).
static std::string lower(std::string text) {
  std::transform(text.begin(), text.end(), text.begin(),
                 [](unsigned char character) { return static_cast<char>(std::tolower(character)); });
  return text;
}

//------------------------------------------------------------------------------
// RFC 3261 section 19.1.1: sip:user@host:port;parameters?headers.
std::string uri_domain(const std::string &uri) {
  const auto scheme = lower(uri.substr(0, uri.find(':')));
  if (scheme != "sip" && scheme != "sips") return {};
  // The user part may hold ';' and '?', never '@'; a parameter or header may not hold an '@' unescaped.
  const auto at = uri.rfind('@');
  const auto start = at == std::string::npos ? uri.find(':') + 1 : at + 1;
  return lower(uri.substr(start, uri.find_first_of(":;?>", start) - start));
}

//------------------------------------------------------------------------------
// The user profile of a partner's users. MCPTT and MCVideo: in a group call the group document decides (the partner has
// checked TS 24.379 clauses 6.3.2.1.8.1 and 6.3.2.1.8.2). Likewise the requests about another user, which name the right
// in the requester's own profile: remotely initiated group calls, private call transfer and forwarding (clauses
// 10.1.5.3.1, 11.1.8.3.1 and 11.1.9.3.1) and another user's affiliations (clause 9.2.2.2). Whether a user may take part
// in an ad hoc group call is checked there (clause 17.3.2.1.2 step 6), and so are the rights in the call or the emergency
// alert of this system it has been brought into (adhoc_right_refused). MCData: likewise by TS 24.282 clauses 11.1 and
// 6.2.8.1; its user's one-to-one lists and size limits are the partner's to apply (clause 9.2.2.3.1 step 7).
Json partner_user_policy(Service service) {
  if (service == Service::mcdata)
    return {{"transmit_data", true},
            {"adhoc", true},
            {"adhoc_participation", true},
            {"adhoc_modify", true},
            {"adhoc_alert_cancel", true},
            {"adhoc_alert_participants", true},
            {"emergency_group", true},
            {"emergency_group_cancel", true},
            {"imminent_peril", true},
            {"imminent_peril_cancel", true},
            {"emergency_private", true},
            {"emergency_private_any", true},
            {"emergency_private_cancel", true},
            {"emergency_alert", true},
            {"alert_cancel", true},
            {"request_affiliated_groups", true},
            {"recommend_affiliation", true},
            {"affiliate_others", true},
            {"regroup", true},
            {"release_any_user", true},
            {"functional_alias_takeover", true},
            {"functional_alias_query", true}};
  return {{"request_affiliated_groups", true},
          {"recommend_affiliation", true},
          {"affiliate_others", true},
          {"functional_alias_takeover", true},
          {"functional_alias_query", true},
          {"adhoc_call",
           {{"participation", true},
            {"allow", true},
            {"emergency", true},
            {"imminent", true},
            {"modify", true},
            {"alert_cancel", true},
            {"alert_participants", true}}},
          {"private_call", {{"transfer", true}, {"transfer_any", true}, {"forward_manual", true}}},
          {"group_call",
           {{"remote_init", true},
            {"emergency", true},
            {"emergency_cancel", true},
            {"imminent", true},
            {"imminent_cancel", true},
            {"alert", true},
            {"alert_cancel", true}}}};
}

//------------------------------------------------------------------------------
// TS 23.280 clause 10.14: the partner systems of the configuration.
PeerMap configured_partners(const Json &interconnection, const std::string &own_domain, bool disable_tls,
                            Service service) {
  PeerMap partners;
  const auto entries = interconnection.value("partners", Json::object());
  if (!entries.is_object()) throw std::runtime_error("interconnection.partners is an object");
  for (const auto &[name, entry] : entries.items()) {
    const auto domain = lower(name);
    if (domain.empty() || domain == lower(own_domain))
      throw std::runtime_error("an interconnection partner has a domain of its own: " + name);
    auto partner = configured_peer(domain, entry, disable_tls, service == Service::mcvideo);
    // It controls its system's calls and groups; the requests it sends to this function's PSI are then also those of a
    // controlling function (psi_request_user).
    partner.controlling = true;
    partner.domain = domain;
    partner.advertise = entry.value("advertise", std::string{});
    partner.kms_uri = entry.value("kms_uri", std::string{});
    partner.adhoc_criteria = entry.value("adhoc_criteria", false);
    const auto aid = entry.value("mutual_aid", std::string("none"));
    if (aid == "groups")
      partner.mutual_aid = ServicePeer::MutualAid::groups;
    else if (aid == "trusted")
      partner.mutual_aid = ServicePeer::MutualAid::trusted;
    else if (aid != "none")
      throw std::runtime_error("the mutual_aid of partner " + name + " is none, groups or trusted");
    partner.user_policy = partner_user_policy(service);
    const auto policy = entry.value("user_policy", Json::object());
    if (!policy.is_object()) throw std::runtime_error("the user_policy of partner " + name + " is an object");
    partner.user_policy.merge_patch(policy);
    // Partners behind one gateway have the SPK shared with it in common: one set of SRTCP contexts under one key, so
    // that no SSRC is used twice under it (RFC 7714 section 8.4).
    if (partner.spk_key)
      for (const auto &[other, known] : partners)
        if (known.spk_key && known.spk_key->csb_id == partner.spk_key->csb_id && known.spk_key->key == partner.spk_key->key)
          partner.spk = known.spk;
    partners[domain] = std::move(partner);
  }
  return partners;
}

//------------------------------------------------------------------------------
// Helper: the partner of an ID by its domain.
std::string partner_of(const PeerMap &peers, const std::string &id) {
  const auto domain = uri_domain(id);
  if (domain.empty()) return {};
  const auto found = peers.find(domain);
  return found != peers.end() && found->second.domain == domain ? found->first : std::string{};
}

//------------------------------------------------------------------------------
// TS 23.280 clause 10.14 (a partner system vouches for its own users).
std::optional<std::string> partner_request_refusal(const ServicePeer &partner, const std::string &asserted,
                                                   const std::string &calling_user, const std::string &calling_group,
                                                   bool of_regroup) {
  if (asserted != partner.service_uri) return "a partner's request asserts the PSI of its server";
  const bool own_group = !calling_group.empty() && uri_domain(calling_group) == partner.domain;
  if (!calling_user.empty() && !of_regroup && !own_group && uri_domain(calling_user) != partner.domain)
    return "a partner speaks for the users of its own domain";
  return std::nullopt;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 16: the application/vnd.3gpp.mcptt-regroup+xml body (or that of the service) in a SIP MESSAGE.
bool regroup_request(const SipMessage &message, const ServiceProfile &service) {
  const auto type = regroup_mime_of(service);
  return message.method == "MESSAGE" &&
         (message.content_type == type || std::any_of(message.parts.begin(), message.parts.end(),
                                                     [&](const auto &part) { return part.content_type == type; }));
}

//------------------------------------------------------------------------------
// Helper: the media address towards a partner; a connected UDP socket has the local address of the route to it.
std::string partner_media_address(const ServicePeer &partner) {
  if (!partner.advertise.empty()) return address_of(partner.advertise);
  sockaddr_in remote{};
  remote.sin_family = AF_INET;
  remote.sin_port = htons(9); // no packet is sent: any port
  if (inet_pton(AF_INET, address_of(partner.media_host).c_str(), &remote.sin_addr) != 1) return {};
  const int descriptor = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
  if (descriptor < 0) return {};
  sockaddr_in local{};
  socklen_t size = sizeof(local);
  char text[INET_ADDRSTRLEN] = {};
  if (connect(descriptor, reinterpret_cast<const sockaddr *>(&remote), sizeof(remote)) == 0 &&
      getsockname(descriptor, reinterpret_cast<sockaddr *>(&local), &size) == 0)
    inet_ntop(AF_INET, &local.sin_addr, text, sizeof(text));
  close(descriptor);
  return text;
}

} // namespace mcx
