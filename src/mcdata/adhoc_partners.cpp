//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Ad hoc groups with the users of partner MCData systems (member functions of DataServer, declared in data_server.hpp).
//   - By criteria: the partners concerned are asked for the users meeting them (TS 24.282 clause 24.4.6.1), which this
//     server names to a partner as the participating function of clauses 24.3.6 and 24.3.5.2.1. A request with criteria
//     waits for the answers (hold_for_partners), at most 3 s; a partner that is late counts once it answers. One
//     question serves every communication and alert with the same criteria: the ad hoc group identity it gives is that of
//     the first of them, and it ends (clause 24.4.6.2) when no session and no alert is by these criteria any more.
//   - The participants of a session by criteria, and the ad hoc group's members, follow the users meeting them (clause
//     24.4.5.2.1), those of this system too.
//   - A participant who has migrated (clauses 24.3.2.1.2 step 2a and 24.4.2.1.1, the 302): the user is reached under the
//     MCData ID in the partner system, and the one who began the communication is told, once for each ad hoc group. The
//     same goes for an SDS or a file over the signalling plane, for which the specification gives nothing.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19).

#include "data_server.hpp"

#include "mcx/adhoc_call.hpp"

namespace mcx {

namespace {
constexpr const char *get_users = "get-userlist-adhoc-group-data-comn-request";
constexpr const char *users_found = "get-userlist-adhoc-group-data-comn-response";
constexpr const char *add_users = "adhoc-group-data-comn-add-participants-request";
constexpr const char *remove_users = "adhoc-group-data-comn-remove-participants-request";
constexpr const char *stop_finding = "adhoc-group-data-comn-release-notification-request";
constexpr const char *moved_warning = "248 communication forwarding due to migration";
constexpr std::uint64_t partner_answer_ms = 3000;
constexpr std::uint64_t watch_check_ms = 1000;
// A question no session or alert is by (yet) is kept this long: the request that asked goes on with the answers.
constexpr std::uint64_t unused_ms = 10000;
// What one partner may have this server watch at a time.
constexpr std::size_t max_watches = 200;
} // namespace

//------------------------------------------------------------------------------
// The criteria a text lists ("affiliated:<MCData group>" and "member:<MCData group>", separated by commas); nothing when
// one is of another kind.
std::optional<std::vector<std::pair<std::string, std::string>>> parse_data_criteria(const std::string &text) {
  std::vector<std::pair<std::string, std::string>> out;
  std::size_t start = 0;
  while (start <= text.size()) {
    auto end = text.find(',', start);
    if (end == std::string::npos) end = text.size();
    std::string criterion = text.substr(start, end - start);
    start = end + 1;
    while (!criterion.empty() && criterion.front() == ' ') criterion.erase(criterion.begin());
    while (!criterion.empty() && criterion.back() == ' ') criterion.pop_back();
    const auto colon = criterion.find(':');
    const auto kind = criterion.substr(0, colon);
    const auto group = colon == std::string::npos ? std::string{} : criterion.substr(colon + 1);
    if ((kind != "affiliated" && kind != "member") || group.empty()) return std::nullopt;
    out.emplace_back(kind, group);
  }
  return out;
}

//------------------------------------------------------------------------------
// The MCData ID a user is reached at now: that in the partner system for one who has migrated there.
std::string DataServer::current_id(const std::string &id) const {
  const auto *mark = migration_.away(id);
  return mark && !mark->partner_id.empty() ? mark->partner_id : id;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.4.6.1 step 5 b) ("copy or modify based on local policy"): the criteria a partner is asked about:
// those naming a group of its system and, with its "adhoc_criteria", the others too. Empty: it is not asked.
std::string DataServer::partner_criteria(const std::string &peer, const std::string &criteria) const {
  std::string out;
  for (const auto &[kind, group] : parse_data_criteria(criteria).value_or(std::vector<std::pair<std::string, std::string>>{}))
    if (peers_.at(peer).adhoc_criteria || partner_of(group) == peer) out += (out.empty() ? "" : ",") + kind + ":" + group;
  return out;
}

//------------------------------------------------------------------------------
// The SIP MESSAGE of clauses 24.4.6.1, 24.4.6.2, 24.3.6.1 step 7 and 24.3.5.2.1 to a partner's server.
void DataServer::send_criteria_message(const std::string &peer, const mcdata::Info &info,
                                       const std::vector<std::string> &users, SipResponseHandler handler) {
  std::vector<BodyPart> parts{{std::string(mcdata::info_mime), mcdata::info_xml(info)}};
  if (!users.empty()) parts.push_back({resource_lists_mime, resource_list_xml(users)});
  const auto [type, body] = message_body(parts, "mcdata-" + random_id());
  sip_.request("MESSAGE", peers_.at(peer).service_uri, type, body,
               towards_peer(peer, {{"P-Asserted-Service", std::string(mcdata::icsi)}}),
               [this, handler = std::move(handler)](const SipResponse &answer) {
                 if (answer.status_code >= 200 && handler) pending_.push_back([handler, answer] { handler(answer); });
               });
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.4.6.1: the partners concerned by the criteria are asked, unless they have been. `found` runs once
// every partner has answered or had its time; false, and it does not run, with nobody to wait for.
bool DataServer::ask_partners(const std::string &criteria, std::function<void()> found) {
  auto asked = asked_criteria_.find(criteria);
  if (asked == asked_criteria_.end()) {
    AskedCriteria entry;
    for (const auto &[peer, server] : peers_)
      if (is_partner(peer))
        if (const auto part = partner_criteria(peer, criteria); !part.empty())
          entry.partners[peer] = {part, {}, monotonic_ms() + partner_answer_ms};
    if (entry.partners.empty()) return false;
    entry.group = new_adhoc_group();
    entry.used = monotonic_ms();
    asked = asked_criteria_.emplace(criteria, std::move(entry)).first;
    for (const auto &[peer, partner] : asked->second.partners) {
      mcdata::Info info;
      info.request_uri = asked->second.group;
      info.participant_criteria = partner.criteria;
      info.request_type = get_users;
      event("mcdata_adhoc_partner_asked",
            {{"group_id", asked->second.group}, {"partner", peer}, {"criteria", partner.criteria}});
      // "shall consider the user served by the terminating participating MCData function are not available".
      send_criteria_message(peer, info, {}, [this, criteria, peer](const SipResponse &answer) {
        if (answer.status_code < 300) return;
        const auto held = asked_criteria_.find(criteria);
        if (held == asked_criteria_.end()) return;
        event("mcdata_adhoc_partner_refused",
              {{"group_id", held->second.group}, {"partner", peer}, {"status", answer.status_code}});
        held->second.partners.at(peer).deadline = 0;
        partner_users_changed(criteria);
      });
    }
  }
  asked->second.used = monotonic_ms();
  if (!asked->second.waiting()) return false;
  asked->second.found.push_back(std::move(found));
  return true;
}

//------------------------------------------------------------------------------
// The users partners named for these criteria.
std::set<std::string> DataServer::partner_users(const std::string &criteria) const {
  std::set<std::string> users;
  if (const auto asked = asked_criteria_.find(criteria); asked != asked_criteria_.end())
    for (const auto &[peer, partner] : asked->second.partners) users.insert(partner.users.begin(), partner.users.end());
  return users;
}

//------------------------------------------------------------------------------
// The identity of a new ad hoc group by criteria: that the partners know it by, while no other group has it.
std::string DataServer::criteria_group(const std::string &criteria) const {
  const auto asked = asked_criteria_.find(criteria);
  if (asked == asked_criteria_.end() || adhoc_groups_.contains(asked->second.group) ||
      adhoc_alerts_.contains(asked->second.group))
    return new_adhoc_group();
  return asked->second.group;
}

//------------------------------------------------------------------------------
// The users a partner named changed, or a partner is no longer waited for: the requests waiting for them go on; the
// sessions and alerts by the criteria take the change (clauses 24.4.5.2.1 and 16.2A.3.4).
void DataServer::partner_users_changed(const std::string &criteria) {
  const auto asked = asked_criteria_.find(criteria);
  if (asked == asked_criteria_.end() || (asked->second.waiting() && !asked->second.found.empty())) return;
  for (auto &[group, alert] : adhoc_alerts_)
    if (alert.criteria == criteria) alert.checked = 0;
  for (auto &[id, group] : adhoc_groups_)
    if (group.criteria == criteria) group.checked = 0;
  for (const auto &found : std::exchange(asked->second.found, {})) found();
}

//------------------------------------------------------------------------------
// The SIP MESSAGEs about the users meeting criteria, from a partner's server: its question or its end of one, for its
// own ad hoc group, or its answers for one of this server. Nothing for any other request.
std::optional<SipResponse> DataServer::criteria_message(const SipMessage &request, const mcdata::Info &info,
                                                        const std::string &peer) {
  const bool asks = info.request_type == get_users || info.request_type == stop_finding;
  const bool tells = info.request_type == add_users || info.request_type == remove_users || info.response_type == users_found;
  if (!is_partner(peer) || (!asks && !tells)) return std::nullopt;
  const auto &group = info.request_uri;
  SipResponse response;
  response.status_code = 200;
  if (asks) {
    if (partner_of(group) != peer) return reject(403, "", {}, "adhoc-criteria");
    if (info.request_type == get_users) return criteria_requested(peer, group, info.participant_criteria);
    if (criteria_watches_.erase(group)) event("mcdata_adhoc_criteria_stopped", {{"group_id", group}, {"partner", peer}});
    return response;
  }
  const auto *list = part(request, resource_lists_mime);
  // Clause 24.4.5.2.1 step 1; an answer without a list names nobody (clause 24.4.6.1 step 1).
  if (!list && info.response_type != users_found)
    return reject(403, "240 Can't determine the adhoc group participants", {}, "adhoc-criteria");
  const auto asked = std::find_if(asked_criteria_.begin(), asked_criteria_.end(), [&](const auto &entry) {
    return entry.second.group == group && entry.second.partners.contains(peer);
  });
  if (asked == asked_criteria_.end()) return reject(403, "247 can't determine the adhoc group", {}, "adhoc-criteria");
  auto &partner = asked->second.partners.at(peer);
  std::set<std::string> named;
  if (list)
    for (const auto &id : parse_resource_list_targets(list->body))
      if (partner_of(id) == peer || uri_domain(id) == uri_domain(service_uri_)) named.insert(id);
  if (info.response_type == users_found) {
    partner.users = std::move(named);
    partner.deadline = 0;
  } else if (info.request_type == add_users) {
    partner.users.insert(named.begin(), named.end());
  } else {
    for (const auto &id : named) partner.users.erase(id);
  }
  event("mcdata_adhoc_partner_users", {{"group_id", group}, {"partner", peer}, {"users", partner.users}});
  pending_.push_back([this, criteria = asked->first] { partner_users_changed(criteria); });
  return response;
}

//------------------------------------------------------------------------------
// Local policy of TS 24.282 clause 24.3.6.1 step 2: a partner learns who is in, or affiliated to, a group of this system
// that has members of the partner's; with its "adhoc_criteria", also in any other group. The users named are those of
// this system and of the partner, never of another; nothing when it may not know.
std::optional<std::set<std::string>> DataServer::watched_users(const std::string &peer, const std::string &criteria) {
  const auto listed_criteria = parse_data_criteria(criteria);
  if (!listed_criteria) return std::nullopt;
  if (!peers_.at(peer).adhoc_criteria)
    for (const auto &[kind, group] : *listed_criteria) {
      const auto document = uri_domain(group) == uri_domain(service_uri_) ? fetch_group_document(group) : std::nullopt;
      if (!document || !shared_with(*document, peer)) return std::nullopt;
    }
  const auto meeting = criteria_members(criteria, false);
  if (!meeting) return std::nullopt;
  std::set<std::string> users;
  for (const auto &id : *meeting)
    if (uri_domain(id) == uri_domain(service_uri_) || partner_of(id) == peer) users.insert(id);
  return users;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.3.6.1: a partner's controlling function asks for the users meeting its criteria: 200 (OK), then
// the users (steps 4 to 8); 403 with warning 240 when they cannot be determined (step 3).
SipResponse DataServer::criteria_requested(const std::string &peer, const std::string &group, const std::string &criteria) {
  const auto held = std::count_if(criteria_watches_.begin(), criteria_watches_.end(), [&](const auto &entry) {
    return entry.first != group && entry.second.peer == peer;
  });
  const auto users = static_cast<std::size_t>(held) < max_watches ? watched_users(peer, criteria) : std::nullopt;
  if (!users) {
    event("mcdata_adhoc_criteria_refused", {{"group_id", group}, {"partner", peer}, {"criteria", criteria}});
    return reject(403, "240 Can't determine the adhoc group participants", {}, "adhoc-criteria");
  }
  event("mcdata_adhoc_criteria_requested",
        {{"group_id", group}, {"partner", peer}, {"criteria", criteria}, {"users", *users}});
  criteria_watches_[group] = {peer, criteria, *users, monotonic_ms()};
  pending_.push_back([this, group, peer, criteria, users = *users] {
    mcdata::Info info;
    info.request_uri = group;
    info.participant_criteria = criteria;
    info.response_type = users_found;
    send_watched(peer, group, info, {users.begin(), users.end()});
  });
  SipResponse response;
  response.status_code = 200;
  return response;
}

//------------------------------------------------------------------------------
// The users for a partner's ad hoc group; a controlling function that no longer knows the group ends the determination.
void DataServer::send_watched(const std::string &peer, const std::string &group, const mcdata::Info &info,
                              const std::vector<std::string> &users) {
  send_criteria_message(peer, info, users, [this, group](const SipResponse &answer) {
    if (answer.status_code == 403 || answer.status_code == 404) criteria_watches_.erase(group);
  });
}

//------------------------------------------------------------------------------
// The tick. The partners that have had their time are waited for no more; the questions nothing is by any more end
// (clause 24.4.6.2). The users newly meeting a partner's criteria, and those no longer meeting them, are told to it
// (clause 24.3.5.2.1). The participants of the ad hoc groups by criteria are determined again.
void DataServer::supervise_criteria(std::uint64_t now) {
  std::vector<std::string> late, over;
  for (auto &[criteria, asked] : asked_criteria_) {
    const bool by_alert = std::any_of(adhoc_alerts_.begin(), adhoc_alerts_.end(),
                                      [&](const auto &entry) { return entry.second.criteria == criteria; });
    const bool by_session = std::any_of(media_.begin(), media_.end(), [&](const auto &entry) {
      const auto group = adhoc_groups_.find(entry.second->group);
      return entry.second->adhoc && group != adhoc_groups_.end() && group->second.criteria == criteria;
    });
    if (by_alert || by_session || asked.waiting()) asked.used = now;
    if (now - asked.used > unused_ms || (asked.session && !by_session && !by_alert)) over.push_back(criteria);
    asked.session = by_session || by_alert;
    for (auto &[peer, partner] : asked.partners)
      if (partner.deadline && now >= partner.deadline) {
        event("mcdata_adhoc_partner_timeout", {{"group_id", asked.group}, {"partner", peer}});
        partner.deadline = 0;
        late.push_back(criteria);
      }
  }
  for (const auto &criteria : late) partner_users_changed(criteria);
  for (const auto &criteria : over) {
    const auto asked = asked_criteria_.extract(criteria);
    for (const auto &[peer, partner] : asked.mapped().partners) {
      mcdata::Info info;
      info.request_uri = asked.mapped().group;
      info.request_type = stop_finding;
      send_criteria_message(peer, info, {}, {});
      event("mcdata_adhoc_partner_stopped", {{"group_id", asked.mapped().group}, {"partner", peer}});
    }
  }
  for (auto &[group, watch] : criteria_watches_) {
    if (now - watch.checked < watch_check_ms) continue;
    watch.checked = now;
    const auto meeting = watched_users(watch.peer, watch.criteria);
    const auto users = meeting.value_or(std::set<std::string>{});
    for (const bool adding : {true, false}) {
      const auto &from = adding ? users : watch.users, &without = adding ? watch.users : users;
      std::vector<std::string> changed;
      std::set_difference(from.begin(), from.end(), without.begin(), without.end(), std::back_inserter(changed));
      if (changed.empty()) continue;
      mcdata::Info info;
      info.request_uri = group;
      info.request_type = adding ? add_users : remove_users;
      event("mcdata_adhoc_criteria_changed",
            {{"group_id", group}, {"partner", watch.peer}, {"added", adding}, {"users", changed}});
      send_watched(watch.peer, group, info, changed);
    }
    watch.users = users;
  }
  supervise_adhoc_participants(now);
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.4.5.2.1 steps 4 and 5: the users newly meeting the criteria of an ad hoc group join it, and are
// invited to its session; those no longer meeting them leave both. As for the alerts (rematch_adhoc_alert) only a change
// of a user's result counts: one who left the session is not invited again.
void DataServer::supervise_adhoc_participants(std::uint64_t now) {
  std::vector<std::string> due;
  for (auto &[id, group] : adhoc_groups_)
    if (!group.criteria.empty() && now - group.checked >= 2000) {
      group.checked = now;
      due.push_back(id);
    }
  for (const auto &id : due) {
    auto &group = adhoc_groups_.at(id);
    const auto meeting = criteria_members(group.criteria);
    if (!meeting) continue;
    std::set<std::string> matching(meeting->begin(), meeting->end());
    matching.erase(group.initiator);
    std::shared_ptr<MediaSession> session;
    for (const auto &[dialog, leg] : media_)
      if (leg->adhoc && leg->group == id && (!session || leg->originating)) session = leg;
    if (!group.determined) { // the session's setup has invited them
      group.determined = true;
      group.matching = std::move(matching);
      continue;
    }
    const auto changes = rematch_adhoc_alert(group.members, group.matching, std::move(matching));
    if (changes.alerted.empty() && changes.withdrawn.empty()) continue;
    std::vector<const User *> invited;
    std::vector<std::string> excluded;
    adhoc_participation_filter(changes.alerted, invited, excluded);
    for (const auto &user : excluded) group.members.erase(user);
    event("mcdata_adhoc_participants_changed",
          {{"group_id", id}, {"added", changes.alerted}, {"removed", changes.withdrawn}, {"excluded", excluded}});
    if (!session) continue;
    std::vector<std::string> ids;
    for (const auto *user : invited) ids.push_back(user->id);
    adhoc_session_change(id, session->key, session->originator, ids, changes.withdrawn, "user no longer meeting the criteria",
                         {});
  }
}

//------------------------------------------------------------------------------
// Whether a response says that an ad hoc group's participant has migrated, and the MCData ID to use.
std::string DataServer::moved_to(const SipResponse &response) const {
  if (response.status_code != 302 || get_header(response.headers, "Warning").find(moved_warning) == std::string_view::npos)
    return {};
  try {
    if (response.content_type == mcdata::info_mime) return mcdata::parse_info(response.body).request_uri;
    for (const auto &body : response.parts)
      if (body.content_type == mcdata::info_mime) return mcdata::parse_info(body.body).request_uri;
  } catch (const std::exception &) {
    // Unreadable: the participant is not reached.
  }
  return {};
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.3.2.1.2 step 2a: a partner's ad hoc group communication for a user of this system who has
// migrated: 302 (Moved Temporarily) with warning 248 and the MCData ID in the partner system. Nothing for a user who has
// not. The specification has it for the session's INVITE; the MESSAGE of an SDS or a file is answered alike.
std::optional<SipResponse> DataServer::adhoc_participant_moved(const mcdata::Info &info) {
  const auto *mark = migration_.away(info.request_uri);
  if (!mark || info.calling_group.empty() || partner_of(info.calling_group).empty() ||
      (!info.request_type.starts_with("adhoc-group-") && !info.request_type.starts_with("ad-hoc-group-")))
    return std::nullopt;
  mcdata::Info moved;
  moved.request_uri = mark->partner_id;
  auto response = reject(302, moved_warning, info.request_uri, "from a peer");
  response.content_type = mcdata::info_mime;
  response.body = mcdata::info_xml(moved);
  return response;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.4.2.1.1, on the 302, step 2, and clause 24.4.6.3: the user who began the communication is told of a
// participant's new MCData ID, once for each ad hoc group: <forwarding-reason> "migrated", <forwarding-target-id> the
// new ID, <mcdata-calling-user-id> the initiator. <mcdata-request-uri> is by step f) iii) the participant's ID before;
// clause 24.4.6.3 has the user told there, which is what routes the MESSAGE to that user in every server: the ID before
// is in <primary-mcdata-id>, as clause 24.4.6.3 step 5 c) iii) has it.
void DataServer::adhoc_redirected(const std::string &group, const std::string &initiator, const std::string &id,
                                  const std::string &moved) {
  if (const auto held = adhoc_groups_.find(group); held != adhoc_groups_.end()) {
    held->second.members.insert(moved);
    if (!held->second.redirected.insert(id).second) return;
  }
  event("mcdata_adhoc_participant_moved",
        {{"group_id", group}, {"user_id", id}, {"moved_to", moved}, {"told", initiator}});
  tell_moved(group, initiator, id, moved);
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.4.6.3: the MESSAGE to a user of an ad hoc group about a participant's new MCData ID.
void DataServer::tell_moved(const std::string &group, const std::string &told, const std::string &id,
                            const std::string &moved) {
  const auto *user = target_user(told);
  if (!user) return;
  mcdata::Info info;
  info.calling_user = told;
  info.calling_group = group;
  info.forwarding_reason = "migrated";
  info.forwarding_target = moved;
  info.partner_id = moved;
  info.primary_id = id;
  alert_message(*user, info, {});
}

//------------------------------------------------------------------------------
// TS 24.282 clause 24.4.3.2 step 2: a participant has left the ad hoc group session to migrate (the Reason of its BYE, or
// of its REFER over a pre-established session): those who remain are told, once each. The user leaves before the partner
// system has permitted the migration, so the new MCData ID is mostly not known yet: <partner-mcdata-id> is then the ID
// the user has, as in the MCPTT and MCVideo servers.
void DataServer::adhoc_left_to_migrate(const std::string &key, const std::string &group, const std::string &id) {
  std::set<std::string> remaining;
  for (const auto &[dialog, leg] : media_)
    if (leg->key == key && leg->owner != id) remaining.insert(leg->owner);
  const auto *mark = migration_.away(id);
  const auto moved = mark ? mark->partner_id : id;
  event("mcdata_adhoc_participant_migrates", {{"group_id", group}, {"user_id", id},
                                              {"moved_to", moved}, {"told", remaining}});
  for (const auto &user : remaining)
    pending_.push_back([this, group, user, id, moved] { tell_moved(group, user, id, moved); });
}

//------------------------------------------------------------------------------
// The answer of an ad hoc group's participant to an SDS or a file over the signalling plane: one who has migrated gets it
// under the new MCData ID.
SipResponseHandler DataServer::adhoc_delivery_answered(const std::string &id, const mcdata::Info &info,
                                                       const std::vector<BodyPart> &binary, const std::string &what,
                                                       const std::string &sender) {
  if (!adhoc_groups_.contains(info.calling_group)) return {};
  return [this, id, info, binary, what, sender](const SipResponse &answer) {
    const auto moved = moved_to(answer);
    if (moved.empty()) return;
    pending_.push_back([this, id, moved, info, binary, what, sender] {
      if (const auto *target = target_user(moved); target && moved != sender) deliver(*target, info, binary, what);
      adhoc_redirected(info.calling_group, sender, id, moved);
    });
  };
}

} // namespace mcx
