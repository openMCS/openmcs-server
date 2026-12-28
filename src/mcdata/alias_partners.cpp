//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Functional aliases of partner MCData systems (member functions of DataServer, declared in data_server.hpp). The owner
// of an alias follows from its domain (alias_owner); a user activates a partner's alias through the procedures of a
// server that does not own it (functional_alias.cpp). Here: a request to such an alias waits for its owner's answer
// about who has activated it (TS 24.282 clause 22.2.2.2.8), and both systems get back to the same state after one of
// them has restarted. That refresh is this implementation's: the subscriptions of clause 22.2.2.2.7 last for good
// (Expires 4294967295), and the activations are in memory.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19), IETF RFC 6665.

#include "data_server.hpp"

namespace mcx {

namespace {
constexpr std::uint64_t answer_wait_ms = 3000;
// An activation of a partner's user ends when its system has missed this many refreshes.
constexpr std::uint64_t missed_refreshes = 3;
} // namespace

//------------------------------------------------------------------------------
// TS 24.282 clause 22.2.2.2.8: a request of a user served here to functional aliases of partners, alone or in the list of
// an ad hoc group communication: it waits until their owners have named the users, and is then handled with them
// (alias_users). Likewise one with criteria for an ad hoc group's participants, for the users partners name (clause
// 24.4.6.1, ask_partners). Nothing when it needs neither, or is being handled again.
std::optional<SipResponse> DataServer::hold_for_partners(const SipMessage &request, const std::string &user) {
  if (participating_only() || peers_.empty() || resuming_) return std::nullopt;
  std::set<std::string> aliases;
  if (const auto *list = part(request, resource_lists_mime)) {
    std::vector<std::string> targets;
    try {
      targets = parse_resource_list_targets(list->body);
    } catch (const std::exception &) {
      return std::nullopt; // refused by the request's own procedure
    }
    for (const auto &target : targets)
      if (!partner_of(target).empty() && alias_definition(target)) aliases.insert(target);
  }
  std::string criteria;
  if (const auto *body = part(request, mcdata::info_mime)) try {
      criteria = mcdata::parse_info(body->body).participant_criteria;
    } catch (const std::exception &) {
      return std::nullopt;
    }
  if (aliases.empty() && criteria.empty()) return std::nullopt;

  struct Wait {
    std::size_t open = 0;
    std::map<std::string, std::vector<std::string>> users;
  };

  const auto wait = std::make_shared<Wait>();
  wait->open = aliases.size();
  // A re-INVITE (a change of the participants) is answered in its own transaction.
  const bool call = request.method == "INVITE" && !media_.contains(request.dialog_id);
  if (call) held_calls_.insert(request.dialog_id);
  const auto go_on = [this, wait, request, call] {
      if (call && !held_calls_.erase(request.dialog_id)) return; // the call has ended meanwhile
      resolved_aliases_ = std::move(wait->users);
      resuming_ = true;
      SipResponse answer;
      try {
        answer = dispatch(request);
        if (!answer.deferred) protect_answer(asserted_identity(request), answer);
      } catch (const std::exception &error) {
        event("mcdata_request_rejected", {{"method", request.method}, {"reason", error.what()}});
        answer = {};
        answer.status_code = 500;
      }
      resolved_aliases_.clear();
      resuming_ = false;
      if (answer.deferred || (call && answer.status_code == 100)) return;
      if (call)
        sip_.answer(request.dialog_id, answer);
      else
        sip_.respond(request.transaction_id, answer);
  };
  if (aliases.empty()) {
    if (!ask_partners(criteria, go_on)) {
      if (call) held_calls_.erase(request.dialog_id);
      return std::nullopt;
    }
  } else {
    event("mcdata_request_waits_for_aliases", {{"user_id", user}, {"method", request.method}, {"aliases", aliases}});
  }
  for (const auto &alias : aliases)
    ask_alias_users(alias, [this, wait, alias, go_on](const std::vector<std::string> &users) {
      // A partner names its own users and those of this system.
      auto &named = wait->users[alias];
      for (const auto &id : users)
        if (partner_of(id) == partner_of(alias) || uri_domain(id) == uri_domain(service_uri_)) named.push_back(id);
      if (--wait->open == 0) go_on();
    });
  SipResponse response;
  response.status_code = 100;
  response.reason = "Trying";
  response.deferred = true;
  return response;
}

//------------------------------------------------------------------------------
// The served user's subscription at a partner is refreshed (RFC 6665 section 4.1.2.2). A partner that does not know it
// any more has restarted: the alias is activated there again, without a take-over from who may have it now.
void DataServer::refresh_alias_owner(const std::string &dialog) {
  sip_.request_in_dialog(
      dialog, "SUBSCRIBE", "", "",
      {{"Event", "presence"},
       {"Expires", "4294967295"},
       {"Accept", "application/pidf+xml"},
       {"P-Asserted-Service", std::string(mcdata::icsi)}},
      [this, dialog](const SipResponse &response) {
        if (response.status_code < 300 || response.status_code == 408 || response.status_code >= 500) return;
        pending_.push_back([this, dialog] {
          const auto lost = alias_upstream_.extract(dialog);
          if (!lost || lost.mapped().ending) return;
          const auto &[id, alias, ending, refreshed] = lost.mapped();
          const auto user = served_aliases_.find(id);
          if (user == served_aliases_.end() || !user->second.contains(alias)) return;
          auto &entry = user->second.at(alias);
          if (entry.status == "deactivating") return;
          entry.status = "activating";
          entry.publish_id.clear(); // no PUBLISH of the user's
          entry.take_over = false;
          event("mcdata_functional_alias_owner_lost", {{"user_id", id}, {"alias", alias}});
          send_alias_onward(id, alias, true);
        });
      });
}

//------------------------------------------------------------------------------
// The tick: a question no owner has answered in time ends with nobody named; the subscriptions at partners are
// refreshed every mcdata.interconnection.alias_refresh_s (the same in both systems); what a partner's users activated
// here ends when their system no longer refreshes its subscription.
void DataServer::supervise_partner_aliases(std::uint64_t now) {
  std::vector<std::string> late, due;
  for (const auto &[dialog, query] : alias_queries_)
    if (now - query.sent >= answer_wait_ms) late.push_back(dialog);
  for (const auto &dialog : late)
    if (auto query = alias_queries_.extract(dialog)) {
      event("mcdata_functional_alias_query_late", {{"alias", query.mapped().alias}});
      query.mapped().then({});
    }
  if (participating_only() || (alias_upstream_.empty() && peer_alias_subscriptions_.empty())) return;
  const auto interval = 1000 * cfg_.at("mcdata")
                                   .value("interconnection", Json::object())
                                   .value("alias_refresh_s", std::uint64_t{60});
  for (auto &[dialog, upstream] : alias_upstream_)
    if (!upstream.ending && now - upstream.refreshed >= interval) {
      upstream.refreshed = now;
      due.push_back(dialog);
    }
  for (const auto &dialog : due) refresh_alias_owner(dialog);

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
    event("mcdata_functional_alias_not_refreshed",
          {{"user_id", subscription.user}, {"alias", subscription.alias}, {"server", subscription.peer}});
    notify_alias_users({subscription.alias});
  }
}

} // namespace mcx
