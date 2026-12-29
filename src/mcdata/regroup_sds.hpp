//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The decisions of a group standalone SDS over the signalling control plane on a regroup with a partner's groups
// (regroup_sds.cpp), kept apart from the SIP engine so that they can be tested on their own
// (tests/test_regroup_sds.cpp): the checks of the group document, the function a request goes to, the constituent
// groups that get the message from the controlling function, and who may report its disposition.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19) clauses 9.2.2.3.1, 9.2.2.4.1.2, 9.2.2.4.2, 9.2.2.5 and 12.2.3.
#pragma once

#include "../server/parts/served_users.hpp"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <optional>
#include <set>
#include <string>
#include <vector>

namespace mcx::features {

//------------------------------------------------------------------------------
// A refusal of a group SDS: the final response and its warning text.
struct SdsRefusal {
  int status = 403;
  const char *warning = "";
};

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.4.2 steps 6 c) to 6 j) at the controlling function and clause 9.2.2.5.2 step 3 at the
// non-controlling one (constituent): what the group document does not allow the sender. The non-controlling function has no
// refusal 148: its group is regrouped. affiliated: the sender's affiliation to the group.
inline std::optional<SdsRefusal> group_sds_refusal(const nlohmann::json &document, const std::string &sender,
                                                   std::size_t size, bool affiliated, bool constituent) {
  using Json = nlohmann::json;
  if (document.value("preconfigured_use_only", false))
    return SdsRefusal{403, "167 call is not allowed on the preconfigured group"};
  if (document.value("disabled", false)) return SdsRefusal{403, "115 group is disabled"};
  const auto settings = document.value("mcdata", Json());
  if (!settings.is_object() || !listed(settings.value("members", Json::array()), sender))
    return SdsRefusal{403, "116 user is not part of the MCData group"};
  if (!settings.value("allow_sds", false)) return SdsRefusal{403, "206 short data service not allowed for this group"};
  if (!settings.value("sds_supported", false)) return SdsRefusal{488, "207 SDS services not supported for this group"};
  if (!constituent && document.value("regrouped", false)) return SdsRefusal{403, "148 group is regrouped"};
  if (!transmit_allowed(settings, sender))
    return SdsRefusal{403, "201 user not authorised to transmit data on this group identity"};
  if (const auto max = settings.value("max_request_bytes", 0u); max && size > max)
    return SdsRefusal{403, "208 user not authorised for MCData communications on this group identity due to exceeding the "
                           "maximum amount of data that can be sent in a single request"};
  if (const auto max = settings.value("max_sds_bytes", 0u); max && size > max)
    return SdsRefusal{403,
                      "217 user not authorised for SDS communications on this group identity due to message size"};
  if (!affiliated) return SdsRefusal{403, "120 user is not affiliated to this group"};
  return std::nullopt;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.3.1 step 4 a): the group whose function a group SDS goes to: the constituent group in
// <associated-group-id> (associated), its non-controlling function first; else the group addressed. Between the servers
// of one system the controlling function has all groups (elsewhere: neither group is a partner's).
inline const std::string &sds_group_to_ask(const std::string &addressed, const std::string &associated,
                                           bool elsewhere) {
  return associated.empty() || !elsewhere ? addressed : associated;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.4.2 step 6 j) iii) and NOTE 5: the constituent group (calling) that speaks for the sender: one of
// the regroup's. A user of this system may name none: this server knows of their affiliation itself.
inline bool constituent_speaks(const std::vector<std::string> &groups, const std::string &calling, bool own_user) {
  if (calling.empty()) return own_user;
  return std::find(groups.begin(), groups.end(), calling) != groups.end();
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.4.2 step 6 l): the constituent groups of partner systems that get the message through their
// non-controlling functions: all but the calling one, whose function serves its members itself. partner_of: the partner a
// group is homed in, empty for this system.
template <typename PartnerOf>
std::vector<std::string> groups_to_address(const std::vector<std::string> &groups, const std::string &calling,
                                           const PartnerOf &partner_of) {
  std::vector<std::string> addressed;
  for (const auto &group : groups)
    if (group != calling && !partner_of(group).empty()) addressed.push_back(group);
  return addressed;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 12.2.3 step 5: who may report the disposition of a message: a recipient, or on a regroup with a
// partner's groups a user of a partner that is affiliated with the regroup now (affiliated), since the function of the
// partner's group chose its recipients.
inline bool may_report(const std::set<std::string> &recipients, const std::set<std::string> *affiliated,
                       const std::string &notifier, bool partner_user) {
  return recipients.contains(notifier) || (affiliated && partner_user && affiliated->contains(notifier));
}

} // namespace mcx::features
