//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Peer registration, both sides (peer_registration.hpp). The clauses are those of TS 24.379 clause 9.2.2; TS 24.281
// clauses 8.2.2.2.6 and 8.2.2.3.3 are the same for MCVideo, without step 10 a0, and TS 24.282 clauses 8.3.2.6 and
// 8.3.3.3 for MCData, without step 10 a0, with the MCData service information (annex D.1).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 24.282 V19.7.0 (Rel-19), RFC 3261,
// RFC 3856, RFC 3903.

#include "parts/peer_registration.hpp"

#include "mcx/http.hpp"
#include "mcx/mcdata.hpp"
#include "request_values.hpp"

#include <algorithm>
#include <ctime>
#include <tuple>

namespace mcx {
namespace {
// TS 24.379, TS 24.281 and TS 24.282 clause 4.4.2: the warning text 116, followed by the service's name and "group".
constexpr std::string_view no_member_text = "116 user is not part of the ";
} // namespace

//------------------------------------------------------------------------------
PeerRegistration::PeerRegistration(PeerRegistrationHost &host, const ServiceProfile &service)
    : host_(host), service_(service) {}

//------------------------------------------------------------------------------
// Helper: an event name with the service's prefix.
std::string PeerRegistration::event_name(std::string_view suffix) const {
  return std::string(service_.event_prefix) + std::string(suffix);
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.2.6 step 2 (TS 24.281 clause 8.2.2.2.6, TS 24.282 clause 8.3.2.6 step 2): the service
// information of a peer registration: the group in <...-request-uri>, the user in <...-calling-user-id>. MCData has its
// own document (TS 24.282 annex D.1).
std::string PeerRegistration::info_body(const std::string &group, const std::string &id) const {
  if (service_.service == Service::mcdata) {
    mcdata::Info info;
    info.request_uri = group;
    info.calling_user = id;
    return mcdata::info_xml(info);
  }
  McpttInfo info;
  info.request_uri = group;
  info.calling_user = id;
  return service_info_xml(info, service_);
}

//------------------------------------------------------------------------------
// Helper: the group and the user of a received peer registration (info_body); throws when the body is missing.
std::pair<std::string, std::string> PeerRegistration::info_of(const SipMessage &message) const {
  if (service_.service != Service::mcdata) {
    const auto info = message_info(message, service_);
    return {info.request_uri, info.calling_user};
  }
  std::optional<mcdata::Info> found;
  for (const auto &part : message.parts)
    if (part.content_type == service_.info_mime) {
      if (found) throw std::runtime_error("duplicate MCData info");
      found = mcdata::parse_info(part.body);
    }
  if (!found) throw std::runtime_error("MCData information missing");
  return {found->request_uri, found->calling_user};
}

//------------------------------------------------------------------------------
// Helper: whether a de-affiliation was refused because the user is no member of the group, so not affiliated to it
// either. TS 24.281 clause 8.2.2.3.3 and TS 24.282 clause 8.3.3.3 have no other 403 for it; TS 24.379 clause 9.2.2.3.3
// has one that keeps the user affiliated (step 10 a0), so for MCPTT the warning text tells (receive).
bool PeerRegistration::no_member(const SipResponse &response) const {
  return response.status_code == 403 &&
         (service_.service != Service::mcptt ||
          get_header(response.headers, "Warning").find(no_member_text) != std::string_view::npos);
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.2.6: the PUBLISH of one served user's (de-)affiliation to one group, to the peer owning the
// group: the Request-URI its PSI (step 1); the service information with the group in <mcptt-request-uri> and the user
// in <mcptt-calling-user-id> (step 2); the service's ICSI in P-Asserted-Service (step 3); Expires 4294967295 for an
// affiliation (step 4), 0 for a de-affiliation (step 5); this server's PSI in P-Asserted-Identity (step 6); a new p-id
// (step 7) and the per-group affiliation PIDF with the user's client while it is affiliated (step 10). RFC 3856: Event
// "presence". The bodies are protected as any body to that peer. A final response above 299 refuses the change (last
// paragraph): an affiliation is removed from the user, a refused de-affiliation (clause 9.2.2.3.3 step 10 a0) keeps
// the user affiliated (registration_refused), unless the user is no member of the group (registration_left). A 2xx
// response settles the user's group information entry (registration_confirmed: TS 24.379 clause 9.2.2.2.7, the outcome
// this server takes from the answer rather than from a subscription to the owning server's affiliation status).
void PeerRegistration::publish_group(const std::string &id, const std::string &client, const std::string &group,
                                     const std::string &name, bool affiliate, bool refresh) {
  GroupAffiliation affiliation;
  affiliation.group_id = group;
  affiliation.user_id = id;
  affiliation.publication_id = random_id();
  if (affiliate) affiliation.clients = {client};
  affiliation.mcvideo = service_.service == Service::mcvideo;
  affiliation.mcdata = service_.service == Service::mcdata;
  const std::string expires = affiliate ? "4294967295" : "0";
  std::vector<SipHeader> headers{{"Event", "presence"},
                                 {"Expires", expires},
                                 {"P-Asserted-Identity", "<" + host_.service_uri() + ">"},
                                 {"P-Asserted-Service", service_.icsi}};
  try {
    const auto parts = host_.seal_for_peer(name, {{service_.info_mime, info_body(group, id)},
                                                  {"application/pidf+xml", group_affiliation_xml(affiliation)}});
    const auto [type, body] = message_body(parts, "mcx-" + random_id());
    host_.publish(host_.peer_table().at(name).service_uri, type, body, host_.route_to(name, std::move(headers)),
                  [this, id, client, group, name, affiliate, refresh](const SipResponse &response) {
                    if (response.status_code < 200) return;
                    host_.schedule([this, id, client, group, name, affiliate, refresh, status = response.status_code,
                                    left = !affiliate && no_member(response)] {
                      if (status >= 300 || !refresh)
                        event(event_name("peer_affiliation_published"), {{"user_id", id},
                                                                         {"group_id", group},
                                                                         {"server", name},
                                                                         {"affiliate", affiliate},
                                                                         {"status", status}});
                      if (status < 300) {
                        host_.registration_confirmed(id, group, affiliate);
                        return;
                      }
                      // A refresh changes nothing the owning server has accepted before: while that server is out of
                      // reach or cannot read the group document, the affiliation stays, and the next refresh repeats it.
                      if (refresh && affiliate && (status == 408 || status == 480 || (status >= 500 && status < 600)))
                        return;
                      // What was published matches the outcome: the user's change below publishes nothing.
                      if (affiliate) {
                        if (const auto found = published_.find(id); found != published_.end())
                          found->second.groups.erase(group);
                      } else if (host_.registration_group_ended(group)) {
                        return; // nothing is left to be affiliated to
                      } else if (left) {
                        host_.registration_left(id, group);
                        return;
                      } else {
                        auto &kept = published_[id];
                        if (kept.client.empty()) kept.client = client;
                        kept.groups[group] = name;
                      }
                      host_.registration_refused(id, group, !affiliate);
                    });
                  });
  } catch (const std::exception &error) {
    event(event_name("peer_affiliation_failed"),
          {{"user_id", id}, {"group_id", group}, {"server", name}, {"reason", error.what()}});
  }
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.2.6 (NOTE 1: one user per PUBLISH): each group whose affiliation changed for a served user
// goes to the controlling server owning that group, one PUBLISH per group: an affiliation for a group newly affiliated
// (or for every group when the client changed, or on a refresh: "due to near expiration of the previously published
// information"), a de-affiliation for a group no longer affiliated. A user whose service authorisation ended, or who is
// withdrawn, is affiliated to no group.
void PeerRegistration::publish(const PeerUser &user, bool withdraw, bool refresh) {
  if (!user.peer.empty()) return;
  std::map<std::string, std::string> wanted;
  if (!withdraw && user.expires > std::time(nullptr))
    for (const auto &group : user.groups) {
      const auto name = host_.registration_group_controller(group);
      const auto peer = host_.peer_table().find(name);
      if (peer != host_.peer_table().end() && peer->second.controlling) wanted[group] = name;
    }
  const auto found = published_.find(user.id);
  const Published before = found == published_.end() ? Published{} : found->second;
  if (wanted.empty())
    published_.erase(user.id);
  else
    published_[user.id] = {user.client, wanted};
  for (const auto &[group, name] : before.groups)
    if (const auto kept = wanted.find(group); kept == wanted.end() || kept->second != name)
      publish_group(user.id, before.client, group, name, false, refresh);
  for (const auto &[group, name] : wanted)
    if (const auto was = before.groups.find(group);
        refresh || before.client != user.client || was == before.groups.end() || was->second != name)
      publish_group(user.id, user.client, group, name, true, refresh);
}

//------------------------------------------------------------------------------
// Helper: the affiliations published again every <service>.registration_refresh_ms, so that a restarted peer learns
// them again.
void PeerRegistration::refresh(std::uint64_t now) {
  notify_changes();
  const auto period = host_.registration_refresh_ms();
  if (!period || host_.peer_table().empty() || now - last_refresh_ < period) return;
  last_refresh_ = now;
  host_.each_registration_user([&](const PeerUser &user) {
    if (user.peer.empty() && user.expires > std::time(nullptr)) publish(user, false, true);
  });
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.3.3 (TS 24.281 clause 8.2.2.3.3): the server owning the group receives a peer's affiliation
// status change of one user to one group: the group from <mcptt-request-uri> (step 1), the user from
// <mcptt-calling-user-id> (step 2); 423 with Min-Expires 4294967295 for no Expires or one between 0 and 4294967295
// (step 3); 403 for a group of no GMS document or not controlled here, or a user who is no member (steps 4 and 5, with
// the warning text 116, which these steps leave open), whose entry from before, as a member, goes with it; 403
// for a de-affiliation the group document forbids (step 10 a0, before the 200 of step 6 that it replaces); else 200
// with the Expires (step 6). A document about another group or user changes nothing (steps 7 and 8); otherwise the
// user's entry is removed from the group (step 10 a) or set with its client (step 11), learning the peer serving the
// user. A participating-only server, and a user served here, are refused (403).
SipResponse PeerRegistration::receive(const SipMessage &message, const std::string &peer) {
  SipResponse response;
  response.status_code = 403;
  if (!host_.registration_accepted()) return response;
  std::string group, id;
  std::optional<GroupAffiliation> document;
  try {
    std::tie(group, id) = info_of(message);
    for (const auto &part : message.parts)
      if (part.content_type == "application/pidf+xml") {
        if (document) throw std::runtime_error("duplicate PIDF");
        document = parse_group_affiliation(part.body);
      }
  } catch (const std::exception &) {
    response.status_code = 400;
    return response;
  }
  // Step 1: the group, step 2: the user (info_of).
  if (group.empty() || id.empty() || !document) {
    response.status_code = 400;
    return response;
  }
  const auto header = get_header(message.headers, "Expires");
  const auto expires = parse_expires(header);
  if (header.empty() || (expires && *expires != 0 && *expires < max_expires_s)) { // step 3
    response.status_code = 423;
    response.headers = {{"Min-Expires", std::to_string(max_expires_s)}};
    return response;
  }
  if (!expires) {
    response.status_code = 400;
    return response;
  }
  const auto refuse = [&](const char *reason) {
    event(event_name("peer_affiliation_refused"),
          {{"user_id", id}, {"group_id", group}, {"server", peer}, {"reason", reason}});
    return response;
  };
  if (const auto user = host_.registration_user_by_id(id);
      user && user->peer.empty() && user->expires > std::time(nullptr))
    return refuse("user served here");
  switch (host_.registration_group_allowed(group, id, peer)) { // 4, 5
  case GroupAdmission::allowed: break;
  case GroupAdmission::refused:
    // The peer holds the user as not affiliated from now on, and so does this server, should the user be a member again.
    if (const auto user = host_.registration_user_by_id(id); user && user->peer == peer && user->groups.contains(group))
      host_.peer_affiliation(id, user->client, peer, group, false);
    response.headers = {
        {"Warning", host_.registration_warning(std::string(no_member_text) + service_.label + " group")}};
    return refuse("unknown group or not a member");
  case GroupAdmission::unavailable:
    // Neither step applies: nothing is known of the group. As clause 6.3.5.2 step 3) for a call.
    response.status_code = 480;
    response.headers = {{"Warning", host_.registration_warning("114 unable to retrieve group document")}};
    return refuse("group document unavailable");
  }
  const bool removing = *expires == 0;
  const bool applies = document->group_id == group && document->user_id == id && // steps 7 and 8
                       document->mcvideo == (service_.service == Service::mcvideo) &&
                       document->mcdata == (service_.service == Service::mcdata);
  if (removing && applies && host_.deaffiliation_refused(id, group)) return refuse("de-affiliation forbidden");
  response.status_code = 200; // step 6
  response.headers = {{"Expires", std::to_string(*expires)}};
  if (!applies) return response;
  const bool affiliated = !removing && !document->clients.empty();
  host_.peer_affiliation(id, document->clients.empty() ? std::string{} : document->clients.front(), peer, group,
                         affiliated);
  event(event_name("peer_affiliation"), {{"user_id", id},
                                         {"group_id", group},
                                         {"server", peer},
                                         {"affiliated", affiliated},
                                         {"p_id", document->publication_id}});
  // Steps 12 and 13 (clause 9.2.2.3.5): the subscribers to the user's status in the group are told, with the p-id.
  host_.schedule([this, group, id, p_id = document->publication_id] {
    for (auto &[dialog, subscription] : subscriptions_)
      if (subscription.group == group && subscription.user == id)
        notify(dialog, subscription, p_id, "active;expires=" + std::to_string(max_expires_s));
  });
  return response;
}

//------------------------------------------------------------------------------
// Helper: whether the subscription's user is affiliated to its group, as the peer's user.
bool PeerRegistration::affiliated(const Subscription &subscription) {
  const auto user = host_.registration_user_by_id(subscription.user);
  return user && user->peer == subscription.peer && user->groups.contains(subscription.group);
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.3.5 (TS 24.281 clause 8.2.2.3.5, TS 24.282 clause 8.3.3.5): a NOTIFY with the user's status in
// the group: the per-group PIDF (clause 9.3.1.2), the user's client with its "expires" while the user is affiliated
// (step 3), and the p-id when a PUBLISH caused it.
void PeerRegistration::notify(const std::string &dialog, Subscription &subscription, const std::string &publication_id,
                              const std::string &state) {
  subscription.affiliated = affiliated(subscription);
  GroupAffiliation document;
  document.group_id = subscription.group;
  document.user_id = subscription.user;
  document.publication_id = publication_id;
  document.mcvideo = service_.service == Service::mcvideo;
  document.mcdata = service_.service == Service::mcdata;
  if (subscription.affiliated) {
    const auto user = host_.registration_user_by_id(subscription.user);
    document.clients = {user->client};
    document.expires = user->expires;
  }
  try {
    host_.registration_notify(dialog, state, group_affiliation_xml(document));
  } catch (const std::exception &error) {
    event(event_name("peer_affiliation_notify_failed"),
          {{"user_id", subscription.user}, {"group_id", subscription.group}, {"reason", error.what()}});
    return;
  }
  event(event_name("peer_affiliation_notified"), {{"user_id", subscription.user},
                                                  {"group_id", subscription.group},
                                                  {"server", subscription.peer},
                                                  {"affiliated", subscription.affiliated},
                                                  {"p_id", publication_id}});
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.3.5: a status that changed without a PUBLISH of the peer (a user no longer a member, for
// example) is notified too.
void PeerRegistration::notify_changes() {
  for (auto &[dialog, subscription] : subscriptions_)
    if (affiliated(subscription) != subscription.affiliated)
      notify(dialog, subscription, {}, "active;expires=" + std::to_string(max_expires_s));
}

//------------------------------------------------------------------------------
// TS 24.379 clause 9.2.2.3.4 (TS 24.281 clause 8.2.2.3.4, TS 24.282 clause 8.3.3.4): the subscription to the affiliation
// status of the user in <...-calling-user-id> in the group in <...-request-uri>, told from the other presence
// subscriptions by its filter (clause 9.3.2.2, affiliation_status_filter). 403 without the service's ICSI in
// P-Asserted-Service, for a group not controlled here and for a user who is no member; 423 with Min-Expires for an
// Expires between 0 and 4294967295; else 200 and a NOTIFY at once (RFC 6665 section 4.2.1.2). Expires 0 fetches the
// status, or in the dialog ends the subscription.
std::optional<SipResponse> PeerRegistration::subscribe(const SipMessage &message, const std::string &peer) {
  SipResponse response;
  const auto header = get_header(message.headers, "Expires");
  const auto expires = parse_expires(header);
  const auto dialog = message.dialog_id;
  Subscription subscription;
  if (const auto held = subscriptions_.find(dialog); held != subscriptions_.end()) {
    if (held->second.peer != peer) {
      response.status_code = 403;
      return response;
    }
    subscription = held->second;
  } else {
    if (std::none_of(message.parts.begin(), message.parts.end(), [](const BodyPart &part) {
          return part.content_type == simple_filter_mime && affiliation_status_filter(part.body);
        }))
      return std::nullopt;
    response.status_code = 403;
    try {
      std::tie(subscription.group, subscription.user) = info_of(message);
    } catch (const std::exception &) {
      return std::nullopt; // no service information: not this procedure
    }
    subscription.peer = peer;
    if (!host_.registration_accepted() || get_header(message.headers, "P-Asserted-Service") != service_.icsi)
      return response;
    if (header.empty() || (expires && *expires != 0 && *expires < max_expires_s)) {
      response.status_code = 423;
      response.headers = {{"Min-Expires", std::to_string(max_expires_s)}};
      return response;
    }
    const auto admission = subscription.user.empty()
                               ? GroupAdmission::refused
                               : host_.registration_group_allowed(subscription.group, subscription.user, peer);
    if (admission != GroupAdmission::allowed) {
      if (admission == GroupAdmission::unavailable) response.status_code = 480;
      event(event_name("peer_affiliation_subscription_refused"), {{"user_id", subscription.user},
                                                                  {"group_id", subscription.group},
                                                                  {"server", peer},
                                                                  {"status", response.status_code}});
      return response;
    }
  }
  if (!header.empty() && !expires) {
    response.status_code = 400;
    return response;
  }
  response.status_code = 200;
  if (expires && *expires == 0) {
    subscriptions_.erase(dialog);
    response.headers = {{"Expires", "0"}};
    host_.schedule(
        [this, dialog, subscription]() mutable { notify(dialog, subscription, {}, "terminated;reason=timeout"); });
    return response;
  }
  if (subscriptions_.insert_or_assign(dialog, subscription).second)
    event(event_name("peer_affiliation_subscribed"),
          {{"user_id", subscription.user}, {"group_id", subscription.group}, {"server", peer}});
  response.headers = {{"Expires", std::to_string(max_expires_s)}};
  host_.schedule([this, dialog] {
    if (const auto held = subscriptions_.find(dialog); held != subscriptions_.end())
      notify(dialog, held->second, {}, "active;expires=" + std::to_string(max_expires_s));
  });
  return response;
}

} // namespace mcx
