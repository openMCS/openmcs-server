// OpenMCS Licence Information : AGPL-3.0-or-later
//
// Functional aliases of a partner system (docs/DEVELOPER_GUIDE.md, "Interconnection"). The owner of an alias follows
// from its domain (McServer::alias_controller); a user activates it through functional_alias_split.cpp. Here: who has
// activated an alias, asked of its owner for a call to it (TS 24.379 clause 9A.2.2.2.8), the requests that wait for the
// answer, and the refreshes by which both systems get back to the same state after one of them has restarted.
#include "server.hpp"

#include <algorithm>

namespace mcx {

namespace {
constexpr std::uint64_t holders_wait_ms = 3000;
// A subscription to an alias's users that no request has needed for this long ends.
constexpr std::uint64_t holders_unused_ms = 600000;
// The answer of a single query (alias_asked_once) is there for the request it was made for this long at most.
constexpr std::uint64_t holders_answer_ms = 60000;
// An activation of a partner's user ends when its system has missed this many refreshes.
constexpr std::uint64_t missed_refreshes = 3;
} // namespace

//------------------------------------------------------------------------------
// The time between the refreshes of a subscription at a partner (mcptt.interconnection.alias_refresh_s, the same in both
// systems). The subscriptions of TS 24.379 clauses 9A.2.2.2.7 and 9A.2.2.2.8 last for good (Expires 4294967295) and
// the activations are in memory: without a refresh neither side would notice that the other has restarted.
std::uint64_t McServer::alias_refresh_ms() const {
  return 1000 * cfg_.at(svc_.name).value("interconnection", Json::object()).value("alias_refresh_s", std::uint64_t{60});
}

//------------------------------------------------------------------------------
// TS 24.281 clause 20.2.2.2.8 step 4: the SUBSCRIBE that resolves an alias has Expires zero: every request asks anew,
// and one NOTIFY answers. TS 24.379 clause 9A.2.2.2.8 NOTE 6 lets MCPTT keep the subscription (4294967295).
bool McServer::alias_asked_once() const { return svc_.service == Service::mcvideo; }

//------------------------------------------------------------------------------
// TS 24.379 clause 9A.2.2.2.8: the users of these aliases of partners are asked for where not known: a subscription
// that names the alias in <mcptt-request-uri> and in the filter. True: `resume` runs once they are known, or have
// taken too long; the dialog is that of a waiting INVITE. False: nothing to wait for.
bool McServer::resolve_partner_aliases(const std::set<std::string> &aliases, const std::string &dialog,
                                       std::function<void()> resume) {
  AliasWait wait{{}, monotonic_ms() + holders_wait_ms, dialog, std::move(resume)};
  for (const auto &alias : aliases) {
    const auto partner = partner_of(alias);
    if (partner.empty()) continue;
    auto &holders = alias_holders_[alias];
    holders.used = monotonic_ms();
    // The answer to an earlier request; not to the one that goes on now with it.
    if (alias_asked_once() && holders.dialog.empty() && !aliases_answered_) holders.known = false;
    if (holders.known) continue;
    wait.aliases.insert(alias);
    if (!holders.dialog.empty()) continue;
    McpttInfo info;
    info.request_uri = alias;
    const auto boundary = "mcx-" + random_id();
    holders.refreshed = monotonic_ms();
    holders.dialog = sip_.subscribe(
        peers_.at(partner).service_uri, "presence", alias_asked_once() ? 0u : 4294967295u,
        route_to(partner, {{"P-Asserted-Identity", "<" + own_service_uri() + ">"},
                           {"P-Asserted-Service", svc_.icsi},
                           {"Accept", "application/pidf+xml"}}),
        [this, alias](const SipResponse &response) {
          if (response.status_code < 300) return;
          schedule([this, alias, status = response.status_code] {
            event("functional_alias_resolution_refused", {{"alias", alias}, {"status", status}});
            alias_holders_.erase(alias);
            resume_alias_waits();
          });
        },
        "multipart/mixed; boundary=" + boundary,
        multipart_body({{svc_.info_mime, service_info_xml_(info)},
                        {std::string(simple_filter_mime), functional_alias_filter_xml(alias, false, false)}},
                       boundary));
    event("functional_alias_resolution_asked", {{"alias", alias}, {"partner", partner}});
  }
  if (wait.aliases.empty()) return false;
  alias_waits_.push_back(std::move(wait));
  return true;
}

//------------------------------------------------------------------------------
// A request of a user served here to functional aliases, some of a partner's (a call to one, clause 11.1.1.4.2 steps
// 8a and 12a; an ad hoc group call's list, clause 17.4.2.2 step 12b; a transfer or forwarding to one): it goes on once
// their users are known.
bool McServer::hold_for_aliases(const SipMessage &message, const User &user, const std::string &event_name,
                                SipResponse &response) {
  if (!user.peer.empty() || peers_.empty()) return false;
  if (message.method != "INVITE" && message.method != "MESSAGE" && message.method != "REFER") return false;
  const auto parts = parts_of(message);
  if (std::none_of(parts.begin(), parts.end(), [this](const auto &part) { return part.content_type == svc_.info_mime; }))
    return false;
  const auto info = message_info(message, svc_);
  if (info.call_to_functional_alias != true && info.session_type != "adhoc") return false;
  std::set<std::string> aliases;
  const auto add = [&](const std::string &entry) {
    const auto id = entry.substr(0, entry.find(';'));
    if (!partner_of(id).empty() && is_functional_alias(id)) aliases.insert(id);
  };
  add(info.called_party);
  if (const auto target = info.service.find("forwarding-target-orig-id"); target != info.service.end())
    add(target->second);
  for (const auto &part : parts)
    if (part.content_type == resource_lists_mime) try {
        for (const auto &entry : parse_resource_list_targets(part.body)) add(entry);
      } catch (const std::exception &) {
        return false; // refused by the request's own procedure
      }
  const bool call = message.method == "INVITE" && !legs_.contains(message.dialog_id);
  if (!resolve_partner_aliases(aliases, call ? message.dialog_id : std::string{},
                               [this, message, id = user.id, event_name, call] {
                                 SipResponse answer;
                                 answer.status_code = 200;
                                 try {
                                   auto *caller = by_id(id);
                                   if (!caller) throw UnknownUser();
                                   user_request(message, *caller, event_name, answer);
                                 } catch (const std::exception &error) {
                                   event("sip_request_rejected", {{"method", message.method}, {"reason", error.what()}});
                                   answer = {};
                                   answer.status_code = 403;
                                 }
                                 if (answer.deferred || (call && answer.status_code == 100)) return;
                                 if (call)
                                   sip_.answer(message.dialog_id, answer);
                                 else
                                   sip_.respond(message.transaction_id, answer);
                               }))
    return false;
  response.status_code = 100;
  response.reason = "Trying";
  response.deferred = true;
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9A.2.2.2.8: the partner's NOTIFY with every user that has activated the alias. A partner names its
// own users and those of this system. False for any other request.
bool McServer::partner_alias_notify(const SipMessage &message, SipResponse &response) {
  if (message.method != "NOTIFY") return false;
  const auto found = std::find_if(alias_holders_.begin(), alias_holders_.end(),
                                  [&](const auto &entry) { return entry.second.dialog == message.dialog_id; });
  if (found == alias_holders_.end()) return false;
  auto &[alias, holders] = *found;
  for (const auto &part : parts_of(message)) {
    if (part.content_type != "application/pidf+xml") continue;
    FunctionalAliasStatus status;
    try {
      status = parse_functional_alias_status(part.body);
    } catch (const std::exception &) {
      response.status_code = 400;
      return true;
    }
    holders.users.clear();
    for (const auto &entry : status.entries)
      if (partner_of(entry.user) == partner_of(alias) || uri_domain(entry.user) == uri_domain(own_service_uri()))
        holders.users.push_back(entry.user);
    holders.known = true;
    event("functional_alias_users", {{"alias", alias}, {"users", holders.users}});
  }
  if (get_header(message.headers, "Subscription-State").starts_with("terminated")) {
    if (alias_asked_once())
      holders.dialog.clear();
    else
      alias_holders_.erase(found);
  }
  schedule([this] { resume_alias_waits(); });
  return true;
}

//------------------------------------------------------------------------------
// The requests whose aliases are all known, refused or late go on.
void McServer::resume_alias_waits() {
  const auto now = monotonic_ms();
  std::vector<AliasWait> due;
  for (auto it = alias_waits_.begin(); it != alias_waits_.end();) {
    const bool late = now >= it->deadline;
    const bool waiting = std::any_of(it->aliases.begin(), it->aliases.end(), [this](const auto &alias) {
      const auto held = alias_holders_.find(alias);
      return held != alias_holders_.end() && !held->second.known;
    });
    if (waiting && !late) {
      ++it;
      continue;
    }
    if (late) // nobody is known to have it, until the partner tells
      for (const auto &alias : it->aliases)
        if (const auto held = alias_holders_.find(alias); held != alias_holders_.end() && !held->second.known) {
          held->second.known = true;
          held->second.users.clear();
          if (alias_asked_once()) held->second.dialog.clear();
        }
    // An alias the partner refused to tell about is asked for again by the next request only.
    for (const auto &alias : it->aliases)
      if (!alias_holders_.contains(alias)) alias_holders_[alias].known = true;
    due.push_back(std::move(*it));
    it = alias_waits_.erase(it);
  }
  aliases_answered_ = true;
  for (const auto &wait : due) try {
      wait.resume();
    } catch (...) {
      aliases_answered_ = false;
      throw;
    }
  aliases_answered_ = false;
  if (!alias_asked_once()) std::erase_if(alias_holders_, [](const auto &entry) { return entry.second.dialog.empty(); });
}

//------------------------------------------------------------------------------
// The served user's subscription at a partner is refreshed (RFC 6665 section 4.1.2.2). A partner that does not know it
// any more has restarted: the alias is activated there again, without a take-over from who may have it now.
void McServer::refresh_alias_owner(const std::string &dialog) {
  sip_.request_in_dialog(
      dialog, "SUBSCRIBE", "", "",
      {{"Event", "presence"},
       {"Expires", "4294967295"},
       {"Accept", "application/pidf+xml"},
       {"P-Asserted-Service", svc_.icsi}},
      [this, dialog](const SipResponse &response) {
        if (response.status_code < 300 || response.status_code == 408 || response.status_code >= 500) return;
        schedule([this, dialog] {
          if (const auto held = std::find_if(alias_holders_.begin(), alias_holders_.end(),
                                             [&](const auto &entry) { return entry.second.dialog == dialog; });
              held != alias_holders_.end()) {
            alias_holders_.erase(held);
            return;
          }
          const auto lost = alias_upstream_.find(dialog);
          if (lost == alias_upstream_.end()) return;
          const auto [id, alias, refreshed] = lost->second;
          alias_upstream_.erase(lost);
          const auto user = served_aliases_.find(id);
          if (user == served_aliases_.end() || !user->second.contains(alias)) return;
          auto &entry = user->second.at(alias);
          if (entry.status == "deactivating") return;
          entry.status = "activating";
          entry.publish_id.clear(); // no PUBLISH of the user's
          entry.take_over = false;
          event("functional_alias_owner_lost", {{"user_id", id}, {"alias", alias}});
          send_alias_onward(id, alias, true);
        });
      });
}

//------------------------------------------------------------------------------
// The tick: requests that have waited long enough go on; subscriptions at partners are refreshed, or ended when no
// longer needed; what a partner's users activated here ends when their system no longer refreshes its subscription.
void McServer::supervise_partner_aliases(std::uint64_t now) {
  if (std::any_of(alias_waits_.begin(), alias_waits_.end(), [&](const auto &wait) { return now >= wait.deadline; }))
    resume_alias_waits();
  if (alias_holders_.empty() && alias_upstream_.empty() && peer_alias_subscriptions_.empty()) return;
  const auto interval = alias_refresh_ms();
  std::vector<std::string> refreshed;
  for (auto it = alias_holders_.begin(); it != alias_holders_.end();) {
    auto &holders = it->second;
    if (alias_asked_once()) {
      it = holders.known && now - holders.used > holders_answer_ms ? alias_holders_.erase(it) : std::next(it);
      continue;
    }
    if (now - holders.used > holders_unused_ms) {
      sip_.request_in_dialog(holders.dialog, "SUBSCRIBE", "", "",
                             {{"Event", "presence"},
                              {"Expires", "0"},
                              {"Accept", "application/pidf+xml"},
                              {"P-Asserted-Service", svc_.icsi}});
      it = alias_holders_.erase(it);
      continue;
    }
    if (holders.known && now - holders.refreshed >= interval) {
      holders.refreshed = now;
      refreshed.push_back(holders.dialog);
    }
    ++it;
  }
  for (auto &[dialog, upstream] : alias_upstream_)
    if (!partner_of(upstream.alias).empty() && now - upstream.refreshed >= interval) {
      upstream.refreshed = now;
      refreshed.push_back(dialog);
    }
  for (const auto &dialog : refreshed) refresh_alias_owner(dialog);

  std::vector<PeerAliasSubscription> lost;
  std::erase_if(peer_alias_subscriptions_, [&](const auto &entry) {
    const auto &subscription = entry.second;
    if (!is_partner(subscription.peer) || now - subscription.refreshed <= missed_refreshes * interval) return false;
    lost.push_back(subscription);
    return true;
  });
  for (const auto &subscription : lost) {
    // Another subscription for the same user and alias: that of its system after a restart.
    const bool followed = std::any_of(
        peer_alias_subscriptions_.begin(), peer_alias_subscriptions_.end(), [&](const auto &entry) {
          return entry.second.alias == subscription.alias && entry.second.user == subscription.user;
        });
    if (subscription.user.empty() || followed || !functional_aliases_.active(subscription.alias, subscription.user))
      continue;
    auto change = functional_aliases_.change();
    std::erase(change.next[subscription.alias], subscription.user);
    functional_aliases_.commit(std::move(change));
    event("functional_alias_deactivated", {{"user_id", subscription.user},
                                           {"aliases", std::vector<std::string>{subscription.alias}},
                                           {"from_peer", subscription.peer},
                                           {"reason", "not refreshed"}});
    alias_status_changed({subscription.user}, {subscription.alias});
  }
}

} // namespace mcx
