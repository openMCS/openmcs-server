// OpenMCS Licence Information : AGPL-3.0-or-later
//
// Ad hoc group calls and emergency alerts by criteria over two systems (docs/DEVELOPER_GUIDE.md,
// "Interconnection"). The controlling function asks the partner systems for the users meeting the criteria (TS 24.379
// clauses 17.4.6.1 and 17.4.6.2); this server answers such a request of a partner as the participating function of
// clauses 17.3.6.1, 17.3.6.2 and 17.3.5.2.1. MCVideo has the same procedures and values (TS 24.281 clauses 22.4.6.1,
// 22.4.6.2, 22.3.6.1, 22.3.6.2 and 22.3.5.2.1).
#include "server.hpp"

#include <algorithm>

namespace mcx {

namespace {
constexpr const char *get_users = "get-userlist-adhoc-group-call-request";
constexpr const char *users_found = "get-userlist-adhoc-group-call-response";
constexpr const char *add_users = "adhoc-group-call-add-participants-request";
constexpr const char *remove_users = "adhoc-group-call-remove-participants-request";
constexpr const char *stop_finding = "adhoc-group-call-release-notification-request";
// The call goes on without a partner that has not named its users by then.
constexpr std::uint64_t partner_answer_ms = 3000;
constexpr std::uint64_t watch_check_ms = 1000;
// What one partner may have this server watch at a time.
constexpr std::size_t max_watches = 200;

//------------------------------------------------------------------------------
// Helper: an element of the service information, or empty.
std::string service_element(const McpttInfo &info, const char *name) {
  const auto found = info.service.find(name);
  return found == info.service.end() ? std::string{} : found->second;
}
} // namespace

//------------------------------------------------------------------------------
// TS 24.379 clause 17.4.6.1 step 5 b) i) ("or modified based on local policy"): the criteria a partner is asked about:
// those naming a group of its system and, with its "adhoc_criteria", the others too. Empty: it is not asked.
std::string McServer::partner_criteria(const std::string &peer, const std::string &criteria) const {
  const bool all = peers_.at(peer).adhoc_criteria;
  std::string out;
  for (const auto &criterion : parse_participant_criteria(criteria))
    if (all || partner_of(criterion.group) == peer)
      out += (out.empty() ? "" : ",") + criterion.kind + ":" + criterion.group;
  return out;
}

//------------------------------------------------------------------------------
// The SIP MESSAGE of clauses 17.4.6.1, 17.4.6.2, 17.3.6.1 step 7 and 17.3.5.2.1 to a partner's server, with the users
// in a resource list.
void McServer::send_criteria_message(const std::string &peer, const McpttInfo &info,
                                     const std::vector<std::string> &users, SipResponseHandler handler) {
  auto parts = service_parts(info);
  if (!users.empty()) parts.push_back({resource_lists_mime, resource_list_xml(users)});
  const auto [type, body] = message_body(parts, "mcx-" + random_id());
  sip_.request("MESSAGE", peers_.at(peer).service_uri, type, body, function_headers(peer), std::move(handler));
}

//------------------------------------------------------------------------------
// TS 24.379 clause 17.4.6.1: the partners concerned by the criteria of an ad hoc group are asked for their users;
// a partner asked before that the new criteria do not concern is told to stop (clause 17.4.6.2). Until a partner has
// answered, the users it named before count. `found` runs once every partner has answered or had its time; without a
// partner to ask, false is returned and it does not run.
bool McServer::ask_partners(const std::string &group, const std::string &criteria, std::function<void()> found) {
  auto &asked = asked_partners_[group];
  asked.found = nullptr;
  for (const auto &[peer, entry] : peers_) {
    const auto part = is_partner(peer) ? partner_criteria(peer, criteria) : std::string{};
    const auto known = asked.partners.find(peer);
    if (part.empty()) {
      if (known == asked.partners.end()) continue;
      asked.partners.erase(known);
      stop_asking(group, peer);
      continue;
    }
    if (known != asked.partners.end() && known->second.criteria == part) continue;
    auto &partner = asked.partners[peer];
    partner.criteria = part;
    partner.deadline = monotonic_ms() + partner_answer_ms;
    McpttInfo info;
    info.request_uri = group;
    info.participant_criteria = part;
    info.service["req-type"] = get_users;
    event("adhoc_partner_asked", {{"group_id", group}, {"partner", peer}, {"criteria", part}});
    send_criteria_message(peer, info, {}, [this, group, peer, part](const SipResponse &answer) {
      if (answer.status_code < 300) return;
      // "consider the user served by the terminating participating MCPTT function are not available".
      schedule([this, group, peer, part, status = answer.status_code] {
        const auto held = asked_partners_.find(group);
        if (held == asked_partners_.end()) return;
        const auto refused = held->second.partners.find(peer);
        if (refused == held->second.partners.end() || refused->second.criteria != part) return;
        event("adhoc_partner_refused", {{"group_id", group}, {"partner", peer}, {"status", status}});
        refused->second.users.clear();
        refused->second.deadline = 0;
        partner_users_changed(group);
      });
    });
  }
  if (asked.partners.empty()) {
    asked_partners_.erase(group);
    return false;
  }
  if (!asked.waiting()) return false;
  asked.found = std::move(found);
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 17.4.6.2: a partner stops determining the users of an ad hoc group.
void McServer::stop_asking(const std::string &group, const std::string &peer) {
  if (!is_partner(peer)) return;
  McpttInfo info;
  info.request_uri = group;
  info.service["req-type"] = stop_finding;
  send_criteria_message(peer, info, {}, {});
  event("adhoc_partner_stopped", {{"group_id", group}, {"partner", peer}});
}

//------------------------------------------------------------------------------
// The users partners named for an ad hoc group, for resolve_participant_criteria.
std::set<std::string> McServer::partner_users(const std::string &group) const {
  std::set<std::string> users;
  if (const auto asked = asked_partners_.find(group); asked != asked_partners_.end())
    for (const auto &[peer, partner] : asked->second.partners) users.insert(partner.users.begin(), partner.users.end());
  return users;
}

//------------------------------------------------------------------------------
// The users a partner named changed, or a partner is no longer waited for: the call or alert waiting for them goes on;
// one going on takes the change at once (TS 24.379 clauses 17.4.5.2.1 and 12.1A.3.3).
void McServer::partner_users_changed(const std::string &group) {
  const auto asked = asked_partners_.find(group);
  if (asked == asked_partners_.end()) return;
  if (asked->second.found) {
    if (asked->second.waiting()) return;
    const auto found = std::exchange(asked->second.found, nullptr);
    return found();
  }
  if (const auto call = sessions_.find(group); call != sessions_.end() && !call->second->criteria.empty())
    revalidate_adhoc(std::shared_ptr<Session>(call->second));
  if (adhoc_alerts_.contains(group)) update_adhoc_alert(group);
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 17.3.6.1 step 2 and 17.3.5.2.1: the users of this system and of the asking partner that meet a
// partner's criteria. Those of another partner are not named to it.
std::set<std::string> McServer::watched_users(const std::string &peer, const std::string &criteria) {
  std::set<std::string> users;
  const auto own = uri_domain(own_service_uri());
  for (const auto &id : resolve_participant_criteria(criteria, {}))
    if (uri_domain(id) == own || partner_of(id) == peer) users.insert(id);
  return users;
}

//------------------------------------------------------------------------------
// Helper: whether a group of this system has members of the partner's.
bool McServer::shared_with(const std::string &group, const std::string &peer) {
  const auto members = group_profile(group).value("members", std::vector<std::string>{});
  return std::any_of(members.begin(), members.end(), [&](const auto &id) { return partner_of(id) == peer; });
}

//------------------------------------------------------------------------------
// Local policy of TS 24.379 clause 17.3.6.1 step 2: a partner learns who is in, or affiliated to, a group of this
// system that has members of the partner's; with its "adhoc_criteria", also in any other group.
bool McServer::criteria_allowed(const std::string &peer, const std::string &criteria) {
  if (peers_.at(peer).adhoc_criteria) return true;
  for (const auto &criterion : parse_participant_criteria(criteria)) {
    if (uri_domain(criterion.group) != uri_domain(own_service_uri()) || !shared_with(criterion.group, peer))
      return false;
  }
  return true;
}

//------------------------------------------------------------------------------
// The SIP MESSAGEs about the users meeting the criteria of an ad hoc group, from a partner's server. Each names the
// ad hoc group in <mcptt-request-uri>: that of a request to this participating function is the partner's, that of an
// answer to this controlling function its own. False for any other request.
bool McServer::criteria_message(const SipMessage &message, const std::string &peer, SipResponse &response) {
  if (message.method != "MESSAGE" || !is_partner(peer)) return false;
  const auto parts = parts_of(message);
  if (std::none_of(parts.begin(), parts.end(), [this](const auto &part) { return part.content_type == svc_.info_mime; }))
    return false;
  const auto info = message_info(message, svc_);
  const auto request = service_element(info, "req-type"), answer = service_element(info, "resp-type");
  const bool asks = request == get_users || request == stop_finding;
  const bool tells = request == add_users || request == remove_users || answer == users_found;
  if (!asks && !tells) return false;
  const auto &group = info.request_uri;
  if (asks) {
    if (partner_of(group) != peer) {
      response.status_code = 403;
      return true;
    }
    if (request == stop_finding) {
      if (criteria_watches_.erase(group)) event("adhoc_criteria_stopped", {{"group_id", group}, {"partner", peer}});
      return true;
    }
    criteria_requested(peer, group, info.participant_criteria, response);
    return true;
  }

  const auto asked = asked_partners_.find(group);
  if (asked == asked_partners_.end() || !asked->second.partners.contains(peer)) {
    response.status_code = 404; // the partner stops its determination (send_watched)
    return true;
  }
  std::set<std::string> named;
  for (const auto &part : parts)
    if (part.content_type == resource_lists_mime)
      for (const auto &id : parse_resource_list_targets(part.body))
        if (partner_of(id) == peer || uri_domain(id) == uri_domain(own_service_uri())) named.insert(id);
  auto &partner = asked->second.partners.at(peer);
  if (answer == users_found) {
    if (info.participant_criteria != partner.criteria) return true; // the answer to criteria changed since
    partner.users = std::move(named);
    partner.deadline = 0;
  } else if (request == add_users) {
    partner.users.insert(named.begin(), named.end());
  } else {
    for (const auto &id : named) partner.users.erase(id);
  }
  event("adhoc_partner_users", {{"group_id", group}, {"partner", peer}, {"users", partner.users}});
  schedule([this, group] { partner_users_changed(group); });
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 17.3.6.1: a partner's controlling function asks for the users meeting the criteria. Clause 4.4:
// 403 with warning 187 when they cannot be determined.
void McServer::criteria_requested(const std::string &peer, const std::string &group, const std::string &criteria,
                                  SipResponse &response) {
  CriteriaWatch watch{peer, criteria, {}, monotonic_ms()};
  const auto held = std::count_if(criteria_watches_.begin(), criteria_watches_.end(),
                                  [&](const auto &entry) { return entry.first != group && entry.second.peer == peer; });
  try {
    if (static_cast<std::size_t>(held) >= max_watches) throw std::runtime_error("too many criteria of the partner");
    if (!criteria_allowed(peer, criteria)) throw std::runtime_error("a group not shared with the partner");
    watch.users = watched_users(peer, criteria);
  } catch (const std::exception &error) {
    event("adhoc_criteria_refused", {{"group_id", group}, {"partner", peer}, {"reason", error.what()}});
    response.status_code = 403;
    response.headers = {{"Warning", warning_value(warn(Warning::adhoc_participants_unknown))}};
    return;
  }
  event("adhoc_criteria_requested",
        {{"group_id", group}, {"partner", peer}, {"criteria", criteria}, {"users", watch.users}});
  criteria_watches_[group] = watch;
  // Steps 4 and 7: after the 200 (OK).
  schedule([this, group, peer, criteria, users = watch.users] {
    McpttInfo info;
    info.request_uri = group;
    info.participant_criteria = criteria;
    info.service["resp-type"] = users_found;
    send_watched(peer, group, info, {users.begin(), users.end()});
  });
}

//------------------------------------------------------------------------------
// The users for a partner's ad hoc group; a controlling function that no longer knows the group ends the determination.
void McServer::send_watched(const std::string &peer, const std::string &group, const McpttInfo &info,
                            const std::vector<std::string> &users) {
  send_criteria_message(peer, info, users, [this, group](const SipResponse &answer) {
    if (answer.status_code == 404) schedule([this, group] { criteria_watches_.erase(group); });
  });
}

//------------------------------------------------------------------------------
// Whether a user served here lacks a right of its own profile for a request about an ad hoc group of a partner, whose
// controlling function has only the partner's user_policy to go by: 403 with the warning. False for a function of this
// system, which reads the profile itself.
bool McServer::adhoc_right_refused(const User &user, const std::string &peer, const char *right,
                                   const std::string &warning, SipResponse &response) {
  if (!is_partner(peer) || user_profile(user.id).value("adhoc_call", Json::object()).value(right, false)) return false;
  event("partner_adhoc_refused", {{"user_id", user.id}, {"partner", peer}, {"right", right}});
  response.status_code = 403;
  response.headers = {{"Warning", warning_value(warning)}};
  return true;
}

//------------------------------------------------------------------------------
// The tick: partners that have had their time are waited for no more; those asked for a call and alert that are over
// stop (TS 24.379 clause 17.4.6.2); the users newly meeting a partner's criteria, and those no longer meeting them, are
// told to it (clause 17.3.5.2.1).
void McServer::supervise_criteria(std::uint64_t now) {
  std::vector<std::string> over, late;
  for (auto &[group, asked] : asked_partners_) {
    if (!sessions_.contains(group) && !adhoc_alerts_.contains(group)) {
      over.push_back(group);
      continue;
    }
    for (auto &[peer, partner] : asked.partners)
      if (partner.deadline && now >= partner.deadline) {
        event("adhoc_partner_timeout", {{"group_id", group}, {"partner", peer}});
        partner.deadline = 0;
        late.push_back(group);
      }
  }
  for (const auto &group : over) {
    const auto asked = asked_partners_.extract(group);
    for (const auto &[peer, partner] : asked.mapped().partners) stop_asking(group, peer);
  }
  for (const auto &group : late) partner_users_changed(group);

  for (auto &[group, watch] : criteria_watches_) {
    if (now - watch.checked < watch_check_ms) continue;
    watch.checked = now;
    std::set<std::string> users;
    try {
      if (criteria_allowed(watch.peer, watch.criteria)) users = watched_users(watch.peer, watch.criteria);
    } catch (const std::exception &) {
      continue; // the group document is not available now
    }
    for (const bool adding : {true, false}) {
      const auto &from = adding ? users : watch.users, &without = adding ? watch.users : users;
      std::vector<std::string> changed;
      std::set_difference(from.begin(), from.end(), without.begin(), without.end(), std::back_inserter(changed));
      if (changed.empty()) continue;
      McpttInfo info;
      info.request_uri = group;
      info.service["req-type"] = adding ? add_users : remove_users;
      event("adhoc_criteria_changed",
            {{"group_id", group}, {"partner", watch.peer}, {"added", adding}, {"users", changed}});
      send_watched(watch.peer, group, info, changed);
    }
    watch.users = std::move(users);
  }
}

} // namespace mcx
