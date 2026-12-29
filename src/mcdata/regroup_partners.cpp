//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Regroups with the groups and users of partner MCData systems (member functions of DataServer, declared in
// data_server.hpp). The system of the user who asks controls the regroup, whose identity is one of its own; a partner is
// the non-controlling function of its groups (TS 24.282 clause 23.2.4) and serves its users (clauses 23.2.2.4, 23.3.2.4),
// as far as its mutual aid goes (mcdata.interconnection, ServicePeer::MutualAid; TS 23.280 clause 10.2.4):
//   - none: it refuses every regroup of its groups;
//   - groups: any of its groups may be regrouped; trusted: only one that has members of the partner that asks.
//
// Communications on the regroup: TS 24.282 has a non-controlling function only for a standalone SDS over the signalling
// control plane (clauses 9.2.2.4.1.2 and 9.2.2.5: regroup_sds.cpp), none for file distribution or the media plane. These
// go the way of a group with members in a partner system: the partner publishes the affiliated members of its groups
// as affiliated with the regroup (clause 8.3.2.6), and the controlling function reaches each of them through it.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19) clauses 23.2.3.1 to 23.2.3.3, 23.2.4 and 23.3.3.

#include "data_server.hpp"

namespace mcx {

//------------------------------------------------------------------------------
// TS 24.282 clauses 23.2.3.1 steps 4 to 7 and 23.3.3.1 steps 4 to 7: the regroup is held here (its partners' affiliations
// arrive while others have not answered yet) and each partner is asked, with its own users for a user regroup. All take it:
// 200 (OK), and the users here are told; else 480 (Temporarily Unavailable), and those that took it are told to remove it.
SipResponse DataServer::regroup_ask_partners(const SipMessage &request, const std::string &tgi, const Regroup &regroup,
                                             const std::map<std::string, std::vector<std::string>> &partners) {
  struct Asked {
    std::size_t open = 0;
    std::set<std::string> taken;
  };

  const auto asked = std::make_shared<Asked>();
  asked->open = partners.size();
  for (const auto &[partner, users] : partners) {
    auto part_of = regroup;
    if (!regroup.users.empty()) part_of.users = users;
    regroup_to_partner(partner, request, part_of,
                       [this, partner = partner, asked, tgi, request](const SipResponse &answer) {
                         if (answer.status_code / 100 == 2) asked->taken.insert(partner);
                         if (--asked->open) return;
                         const auto held = regroups_.find(tgi);
                         if (held == regroups_.end()) return;
                         SipResponse response;
                         response.status_code = 200;
                         if (asked->taken == held->second.partners) {
                           regroup_notify(request, held->second.affiliated, "create", held->second.document);
                         } else {
                           const auto state = held->second;
                           regroup_forget(held);
                           Regroup removal;
                           removal.action = "remove";
                           removal.regroup_uri = tgi;
                           for (const auto &taken : asked->taken) regroup_to_partner(taken, request, removal, {});
                           response = reject(480, "", state.creator, "regroup");
                         }
                         sip_.respond(request.transaction_id, response);
                       });
  }
  SipResponse response;
  response.status_code = 100;
  response.deferred = true;
  return response;
}

//------------------------------------------------------------------------------
// The SIP MESSAGE to a partner's function (clause 23.2.3.1 step 4 b) to h), clause 23.2.3.2 step 5, clauses 23.3.3.1 and
// 23.3.3.2 likewise): the MCData info of the request without what is for this system only, and the regroup document.
void DataServer::regroup_to_partner(const std::string &partner, const SipMessage &request, const Regroup &regroup,
                                    SipResponseHandler answered) {
  mcdata::Info info;
  if (const auto *body = part(request, mcdata::info_mime)) info = mcdata::parse_info(body->body);
  info.access_token.clear();
  info.client_id.clear();
  const auto [type, body] =
      message_body({{std::string(mcdata::info_mime), mcdata::info_xml(info)},
                    {std::string(regroup_mime_of(mcdata_service)), regroup_xml(regroup, mcdata_service)}},
                   "mcdata-" + random_id());
  auto headers = passed_on_headers(request.headers);
  headers.push_back({"P-Asserted-Service", std::string(mcdata::icsi)});
  sip_.request("MESSAGE", peers_.at(partner).service_uri, type, body, towards_peer(partner, std::move(headers)),
               [this, partner, action = regroup.action, tgi = regroup.regroup_uri,
                answered = std::move(answered)](const SipResponse &answer) {
                 if (answer.status_code < 200) return;
                 event("mcdata_regroup_partner_answered", {{"partner", partner},
                                                           {"regroup", tgi},
                                                           {"action", action},
                                                           {"status", answer.status_code},
                                                           {"warning", std::string(get_header(answer.headers, "Warning"))}});
                 if (answered) pending_.push_back([answered, answer] { answered(answer); });
               });
}

//------------------------------------------------------------------------------
// Helper: the regroup is over in this server: its constituent groups are free again.
void DataServer::regroup_forget(std::map<std::string, RegroupState>::iterator held) {
  const auto tgi = held->first;
  for (const auto &group : held->second.groups)
    if (const auto by = regrouped_by_.find(group); by != regrouped_by_.end() && by->second == tgi)
      regrouped_by_.erase(by);
  regroups_.erase(held);
  if (ended_regroups_.size() >= 1024) ended_regroups_.erase(ended_regroups_.begin());
  ended_regroups_.insert(tgi);
}

//------------------------------------------------------------------------------
// Helper: whether a group of this system has MCData members of the partner's.
bool DataServer::shared_with(const Json &document, const std::string &peer) const {
  const auto members = document.value("mcdata", Json::object()).value("members", Json::array());
  return std::any_of(members.begin(), members.end(),
                     [&](const auto &id) { return id.is_string() && partner_of(id.template get<std::string>()) == peer; });
}

//------------------------------------------------------------------------------
// TS 24.282 clauses 23.2.4.1 and 23.2.4.2 at the non-controlling function, 23.2.2.4, 23.2.2.5, 23.3.2.4 and 23.3.2.5 at the
// terminating participating function: a partner's controlling function creates or removes a regroup of its own. A creation
// is refused for an identity in use, a preconfigured group both systems do not share (each needs its configuration and
// keys), a user of another system, and a group that is unknown, regrouped already or without mutual aid.
SipResponse DataServer::partner_regroup(const SipMessage &request, const std::string &peer, const Regroup &regroup) {
  const auto &tgi = regroup.regroup_uri;
  SipResponse response;
  response.status_code = 200;
  if (regroup.action == "remove") {
    const auto held = regroups_.find(tgi);
    if (held == regroups_.end() || held->second.controller != peer)
      return reject(403, "163 the group identity indicated in the request does not exist", {}, "partner-regroup");
    pending_.push_back([this, tgi] { regroup_end_here(tgi); });
    return response;
  }
  const auto refuse = [&](int status, const char *warning, const char *reason) {
    event("mcdata_partner_regroup_refused", {{"regroup", tgi}, {"partner", peer}, {"reason", reason}});
    return reject(status, warning, {}, "partner-regroup");
  };
  if (regroup.action != "create" || regroup.groups.empty() == regroup.users.empty())
    return refuse(400, "", "neither groups nor users, or both");
  if (regroups_.contains(tgi) || fetch_group_document(tgi))
    return refuse(403, "165 group ID for regroup already in use", "identity in use");
  const auto own = uri_domain(service_uri_);
  const auto preconfigured = fetch_group_document(regroup.preconfigured_group);
  if (!preconfigured ||
      (partner_of(regroup.preconfigured_group) != peer && !shared_with(*preconfigured, peer)))
    return refuse(480, "", "a preconfigured group both systems do not share");
  RegroupState state;
  state.preconfigured = regroup.preconfigured_group;
  state.groups = regroup.groups;
  state.controller = peer;
  for (const auto &id : regroup.users) {
    if (uri_domain(id) != own) return refuse(403, "", "a user of another system");
    if (const auto *user = by_id(id); user && user->peer.empty()) state.members.insert(id);
  }
  state.affiliated = state.members;
  const auto aid = peers_.at(peer).mutual_aid;
  std::vector<std::string> owned;
  for (const auto &group : regroup.groups) {
    if (uri_domain(group) != own) {
      // Clause 23.2.4.1 step 5: a user served here is told of a regroup of another system's group here.
      for (const auto &[sip, served] : users_)
        if (served.peer.empty() && served.groups.contains(group)) {
          state.members.insert(served.id);
          state.affiliated.insert(served.id);
        }
      continue;
    }
    if (aid == ServicePeer::MutualAid::none) return refuse(403, "", "no mutual aid");
    const auto document = fetch_group_document(group);
    if (!document) return refuse(403, "163 the group identity indicated in the request does not exist", "unknown group");
    if (aid == ServicePeer::MutualAid::trusted && !shared_with(*document, peer))
      return refuse(403, "", "a group not shared with the partner");
    if (regrouped_by_.contains(group)) return refuse(403, "148 group is regrouped", "regrouped already");
    owned.push_back(group);
    for (const auto &member : document->value("mcdata", Json::object()).value("members", Json::array())) {
      if (!member.is_string() || !partner_of(member.get<std::string>()).empty()) continue;
      state.members.insert(member.get<std::string>());
      if (affiliated(member, group)) state.affiliated.insert(member.get<std::string>());
    }
  }
  if (!regroup.groups.empty() && owned.empty()) return refuse(403, "", "no group of this system");
  // Clause 23.3.3.1 step 7: none of the users is served here.
  if (!regroup.users.empty() && state.members.empty()) return refuse(480, "", "no user is served here");
  for (const auto &group : owned) regrouped_by_[group] = tgi;
  // The users are told without <users-for-regroup> of a group regroup and the like (clause 23.2.2.4 step 3 e)).
  state.document = regroup_xml(regroup, mcdata_service);
  state.request.headers = request.headers;
  state.request.parts = request.parts;
  regroups_[tgi] = state;
  ended_regroups_.erase(tgi);
  event("mcdata_partner_regroup", {{"regroup", tgi},
                                   {"partner", peer},
                                   {"preconfigured_group", state.preconfigured},
                                   {"groups", state.groups},
                                   {"members", state.members},
                                   {"affiliated", state.affiliated}});
  pending_.push_back([this, request, affiliated = state.affiliated, document = state.document] {
    publish_affiliations();
    regroup_notify(request, affiliated, "create", document);
  });
  return response;
}

//------------------------------------------------------------------------------
// A regroup a partner controls ends in this system: its users here are told, its groups are free again and the
// affiliations with it are withdrawn. Also when the partner no longer knows it (a restart), or its groups would stay
// regrouped for ever.
void DataServer::regroup_end_here(const std::string &tgi) {
  const auto held = regroups_.find(tgi);
  if (held == regroups_.end() || held->second.controller.empty()) return;
  const auto state = held->second;
  regroup_forget(held);
  Regroup notice;
  notice.action = "remove";
  notice.regroup_uri = tgi;
  event("mcdata_partner_regroup_ended", {{"regroup", tgi}, {"partner", state.controller}, {"told", state.affiliated}});
  regroup_notify(state.request, state.affiliated, "remove", regroup_xml(notice, mcdata_service));
}

} // namespace mcx
