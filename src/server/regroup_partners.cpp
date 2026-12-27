//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Regroups with the groups and users of a partner MCPTT system (member functions of McServer). The system of the user
// who asks controls the regroup; a partner answers for its own groups, as far as its mutual aid relationship goes
// (ServicePeer::MutualAid).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clauses 10.1.1.4.1.2, 10.1.1.5.2.2, 10.1.1.5.2.3 and 16; TS 23.379 clause
// 10.6.2.4; IETF RFC 5318.

#include "server.hpp"

namespace mcx {

namespace {

constexpr const char *refused_list_header = "P-Refused-URI-List";
constexpr const char *resource_lists_type = "application/resource-lists+xml";

} // namespace

//------------------------------------------------------------------------------
// TS 24.379 clause 10.1.1.4.1.2: whether a call on the regroup is a session of MCPTT functions, the constituent groups
// controlled elsewhere joining through their non-controlling functions: a temporary group of the GMS, and a group
// regroup with a partner system. In a regroup within one system the controlling function invites every member itself.
bool McServer::session_of_functions(const RegroupState &regroup) const {
  if (regroup.temporary) return true;
  if (regroup.groups.empty()) return false;
  return is_partner(regroup.controller) ||
         std::any_of(regroup.groups.begin(), regroup.groups.end(),
                     [&](const std::string &group) { return !partner_of(group).empty(); });
}

//------------------------------------------------------------------------------
// Helper: whether a partner system has a constituent group or a member of the regroup.
bool McServer::regroup_involves(const RegroupState &regroup, const std::string &peer) const {
  const auto of_peer = [&](const std::string &id) { return partner_of(id) == peer; };
  return std::any_of(regroup.groups.begin(), regroup.groups.end(), of_peer) ||
         std::any_of(regroup.users.begin(), regroup.users.end(), of_peer);
}

//------------------------------------------------------------------------------
// Local policy of TS 24.379 clauses 16.2.4.1 and 16.3.2.4 for a creation request from a partner's controlling function;
// nothing when it may go on. The regroup's identity is one of the partner's and free here. The preconfigured group is
// shared by both systems, as each needs its configuration and keys. A regroup of users names users of this system
// only. A regroup of groups names a group of this system, and needs the mutual aid its calls will need (clause
// 10.1.1.5.2.2 steps 4 and 5): refused now, no member is told of a regroup that cannot be used.
std::optional<SipResponse> McServer::partner_regroup_refused(const std::string &peer, const Regroup &regroup) {
  const auto refuse = [&](Warning warning, const char *reason) {
    SipResponse response;
    response.status_code = 403;
    response.headers = {
        {"Warning", warning_value(warn(warning, warning == Warning::function_not_allowed ? reason : ""))}};
    event("partner_regroup_refused", {{"regroup", regroup.regroup_uri}, {"partner", peer}, {"reason", reason}});
    return response;
  };
  const auto own = uri_domain(own_service_uri());
  if (partner_of(regroup.regroup_uri) != peer)
    return refuse(Warning::function_not_allowed, "a regroup identity of another system");
  if (!regroups_.contains(regroup.regroup_uri) && regroup_identity_taken(regroup.regroup_uri))
    return refuse(Warning::regroup_id_in_use, "identity in use");
  try {
    (void)group_profile(regroup.preconfigured_group);
    if (uri_domain(regroup.preconfigured_group) == own && !shared_with(regroup.preconfigured_group, peer))
      throw std::runtime_error("no member of the partner");
  } catch (const std::exception &) {
    return refuse(Warning::function_not_allowed, "a preconfigured group both systems do not share");
  }
  if (regroup.groups.empty()) {
    if (std::any_of(regroup.users.begin(), regroup.users.end(),
                    [&](const std::string &id) { return uri_domain(id) != own; }))
      return refuse(Warning::function_not_allowed, "a user of another system");
    return std::nullopt;
  }
  const auto aid = peers_.at(peer).mutual_aid;
  if (aid == ServicePeer::MutualAid::none) return refuse(Warning::isfocus_already_assigned, "no mutual aid");
  std::size_t owned = 0;
  for (const auto &group : regroup.groups) {
    if (uri_domain(group) != own) continue;
    ++owned;
    try {
      (void)group_profile(group);
      if (aid == ServicePeer::MutualAid::trusted && !shared_with(group, peer))
        return refuse(Warning::isfocus_already_assigned, "members of a group not shared with the partner");
    } catch (const std::exception &) {
      return refuse(Warning::group_unknown, "unknown group");
    }
  }
  if (owned == 0) return refuse(Warning::function_not_allowed, "no group of this system");
  return std::nullopt;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 10.1.1.5.2.2 steps 4 and 5 and clause 10.1.1.5.2.3 step 3: the answer to a partner's INVITE for a
// constituent group when this function does not join the call: without mutual aid 403 (Forbidden) with warning 128;
// with trusted mutual aid 403 with the group's affiliated members (RFC 5318), for a group shared with the partner,
// else warning 128. Nothing when this function joins as the non-controlling function.
std::optional<SipResponse> McServer::mutual_aid_answer(const std::string &peer, const McpttInfo &info) {
  const auto aid = peers_.at(peer).mutual_aid;
  if (aid == ServicePeer::MutualAid::groups) return std::nullopt;
  const auto &group = info.request_uri;
  SipResponse response;
  response.status_code = 403;
  response.peer_route = "<" + peers_.at(peer).route + ";lr>";
  if (aid == ServicePeer::MutualAid::trusted && shared_with(group, peer)) {
    std::vector<std::string> members;
    for (const auto &id : group_profile(group).at("members").get<std::vector<std::string>>())
      if (affiliated_through(id, group)) members.push_back(id);
    BodyPart list{resource_lists_type, resource_list_xml(members)};
    list.content_id = random_id() + "@" + uri_domain(own_service_uri());
    response.headers = {{refused_list_header, "<cid:" + list.content_id + ">"}};
    McpttInfo about;
    about.request_uri = info.calling_group;
    about.calling_group = group;
    response.parts = priority_parts(about);
    response.parts.push_back(std::move(list));
    event("constituent_members_named",
          {{"group_id", group}, {"temporary_group_id", info.calling_group}, {"partner", peer}, {"users", members}});
    return response;
  }
  response.headers = {{"Warning", warning_value(warn(Warning::isfocus_already_assigned))}};
  event("non_controlling_refused",
        {{"group_id", group}, {"temporary_group_id", info.calling_group}, {"reason", "no mutual aid"}});
  return response;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 10.1.1.4.1.2: a non-2xx final response with a P-Refused-URI-List header field and a resource list
// names the members of the constituent group, whom this controlling function invites itself, up to the call's maximum
// number of participants (step 1, invite_member). Only users of the two systems count. The partner has checked their
// affiliation to its group, which regrouped is an affiliation to the regroup. Whether members were named.
bool McServer::invite_trusted_members(const std::shared_ptr<Session> &session, const std::string &group,
                                      const SipResponse &answer) {
  if (!current_session(session) || get_header(answer.headers, refused_list_header).empty()) return false;
  const auto held = regroups_.find(session->group);
  if (held == regroups_.end() || !held->second.controlling) return false;
  const auto peer = non_controlling(group);
  std::vector<std::string> named;
  for (const auto &part : answer.parts)
    if (part.content_type == resource_lists_type) try {
        for (const auto &id : parse_resource_list_targets(part.body))
          if (partner_of(id) == peer || uri_domain(id) == uri_domain(own_service_uri())) named.push_back(id);
      } catch (const std::exception &error) {
        event("trusted_members_unreadable", {{"group_id", group}, {"partner", peer}, {"reason", error.what()}});
      }
  held->second.named[group] = {named.begin(), named.end()};
  event("trusted_members", {{"group_id", group}, {"regroup", session->group}, {"partner", peer}, {"users", named}});
  // A chat call's members join it themselves.
  for (const auto &id : named) {
    if (session->chat || !target_user(id)) continue;
    held->second.affiliated.insert(id);
    if (std::find(session->members.begin(), session->members.end(), id) == session->members.end())
      session->members.push_back(id);
    try {
      invite_member(session, id);
    } catch (const std::exception &error) {
      event("fanout_failed", {{"reason", error.what()}, {"user_id", id}, {"session_uri", session->uri}});
    }
    if (has_leg(*session, id)) session->invited.insert(id);
  }
  return !named.empty();
}

//------------------------------------------------------------------------------
// A partner that lost a regroup it controlled (a restart) answers its removal with warning 163, the group unknown: the
// regroup is over, and ends here too, or its constituent groups would stay regrouped.
void McServer::regroup_forgotten(const std::string &regroup, const std::string &owner, const SipResponse &answer) {
  const auto held = regroups_.find(regroup);
  if (held == regroups_.end() || held->second.controller != owner || !is_partner(owner)) return;
  if (get_header(answer.headers, "Warning").find(warn(Warning::group_unknown)) == std::string_view::npos) return;
  event("regroup_forgotten", {{"regroup", regroup}, {"partner", owner}});
  regroup_end_here(regroup, held->second);
}

//------------------------------------------------------------------------------
// A regroup a partner controls ends in this system only: its members here are told and its constituent groups are
// free again. A later INVITE of the partner for one of them finds no regroup.
void McServer::regroup_end_here(const std::string &regroup, const RegroupState state) {
  regroup_discard(regroup, state);
  event("regroup_removed", {{"regroup", regroup}, {"server", state.controller}, {"controlling", false}});
  Regroup notice{"remove", regroup, {}, state.groups, {}};
  if (!state.groups.empty())
    schedule([this, notice, was_told = state.told] { regroup_notify(notice, false, was_told, {}); });
  else
    schedule([this, notice, told = std::vector<std::string>(state.affiliated.begin(), state.affiliated.end())] {
      regroup_user_notify(notice, told, false, {});
    });
}

} // namespace mcx
