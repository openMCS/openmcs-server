//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Migration of an MCPTT or MCVideo user to a partner system (TS 24.379 and TS 24.281 clause 7A): this server as the
// partner server, which asks the user's own system before it serves the user, and as the primary server, which permits
// it, marks the user as migrated and tells the partner when the user is back or has moved on. A user migrates with both
// services, each server knowing its own. Clause 7A is the same in both, but that TS 24.281 has the deauthorization
// notification in clause 7A.6.3 and not in 7A.6.2.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19), TS 33.180
// V19.4.0 (Rel-19).

#include "server.hpp"

#include "parts/partners.hpp"

#include <algorithm>

namespace mcx {
namespace {
// How long a service authorisation waits for the answer of the user's own system: shorter than the SIP core's and the
// client's transactions (RFC 3261 timer F, 32 s).
constexpr std::uint64_t permission_wait_ms = 10000;

const char *const authorization_request = "migration-service-authorization-request";
const char *const authorization_response = "migration-service-authorization-response";
const char *const deauthorization = "migration-service-deauthorization-notification";
const char *const authorized_notice = "mc-service-authorisation-notify-request";

// The claim of the access token that names the user's ID in the primary system, "primary_mcptt_id" or
// "primary_mcvideo_id".
std::string primary_claim(const ServiceProfile &service) { return std::string("primary_") + service.id_claim; }
} // namespace

//------------------------------------------------------------------------------
// Helper: a service element of the service information; empty without one.
static std::string element(const McpttInfo &info, const char *name) {
  const auto found = info.service.find(name);
  return found == info.service.end() ? std::string{} : found->second;
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.3, 7A.3.6, 7A.6.1 and 7A.6.2: a SIP MESSAGE to the PSI of the partner's server of this service (or of the
// gateway that stands for it).
void McServer::send_migration(const std::string &partner, const McpttInfo &info, std::function<void(int)> done) {
  auto headers = relayed_to(partner);
  headers.push_back({"P-Asserted-Service", svc_.icsi});
  const auto kind = element(info, "req-type").empty() ? element(info, "resp-type") : element(info, "req-type");
  sip_.request("MESSAGE", peers_.at(partner).service_uri, svc_.info_mime, service_info_xml_(info), headers,
               [this, partner, kind, done = std::move(done)](const SipResponse &response) {
                 if (response.status_code < 200) return;
                 event("migration_message_answered",
                       {{"partner", partner}, {"kind", kind}, {"status", response.status_code}});
                 if (done) schedule([done, status = response.status_code] { done(status); });
               });
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.2 and 7A.3.3: the client's REGISTER (its opened parts) with the access token of this system's
// IdMS, the MC service ID in the primary system and the selected user profile index. The initial authorisation of step
// 1: the account the token names is that primary user's (primary_claim), whose system is a partner. Returns
// false for a REGISTER that is no migration request.
bool McServer::migration_register(const std::string &identity, const SipMessage &opened) {
  const auto info = message_info(opened, svc_);
  const auto index = element(info, "selected-user-profile-index");
  if (info.access_token.empty() || info.request_uri.empty() || index.empty()) return false;
  const auto partner = partner_of(info.request_uri);
  const auto claims = tokens_.verify(info.access_token, svc_);
  if (partner.empty() || !claims || claims->value("sip_uri", "") != identity ||
      claims->value("token_type", "") != "access" || claims->value(primary_claim(svc_), "") != info.request_uri) {
    event("migration_refused", {{"user", identity}, {"primary_id", info.request_uri}, {"reason", "initial authorisation"}});
    return true;
  }
  const auto id = claims->at(svc_.id_claim).get<std::string>();
  // A registration refreshed: the user's system has permitted it.
  if (const auto *known = migration_.visitor(id); known && known->permitted && known->primary_id == info.request_uri)
    return true;
  migration_.set_visitor(id, {partner, info.request_uri, false, false, monotonic_ms()});
  McpttInfo request;
  request.request_uri = info.request_uri;
  request.partner_mcvideo_id = id;
  request.service = {{"req-type", authorization_request}, {"selected-user-profile-index", index}};
  event("migration_requested", {{"user_id", id}, {"primary_id", info.request_uri}, {"partner", partner}});
  send_migration(partner, request, [this, id](int status) {
    const auto *visitor = migration_.visitor(id);
    if (status >= 300 && visitor && !visitor->permitted) migration_decided(id, false, "the partner system: " + std::to_string(status));
  });
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.3.5: the user's own system has answered (or cannot): the mapping is stored, or dropped, and the
// service authorisation that waited for it goes on.
void McServer::migration_decided(const std::string &id, bool permitted, const std::string &reason) {
  const auto *visitor = migration_.visitor(id);
  if (!visitor) return;
  auto user = *visitor;
  event(permitted ? "migration_permitted" : "migration_refused",
        {{"user_id", id}, {"primary_id", user.primary_id}, {"partner", user.partner}, {"reason", reason}});
  if (permitted) {
    user.permitted = true;
    migration_.set_visitor(id, user);
  } else {
    migration_.forget_visitor(id);
  }
  const auto held = held_authorizations_.find(id);
  if (held == held_authorizations_.end()) return;
  const auto waiting = std::move(held->second);
  held_authorizations_.erase(held);
  waiting.resume();
}

//------------------------------------------------------------------------------
// Whether the service authorisation of an account goes on now. That of a partner's user needs the permission of the
// user's own system: asked for already, the request is held until it comes (the client has no other word of it: the
// SIP core has answered its REGISTER, so the 200 (OK) of clause 7A.3.5 step 2 is the one to this request); not asked
// for, the client has not registered for migration (clause 7A.2.1), and it is refused; so is a partner's user whose
// account has no ID of this service in the primary system.
bool McServer::migration_admits(const Json &claims, const SipMessage &message, SipResponse &response,
                                std::function<void(SipResponse &)> resume) {
  const auto primary = claims.value(primary_claim(svc_), "");
  if (primary.empty() && claims.value("primary_mcptt_id", "").empty()) return true;
  const auto id = claims.at(svc_.id_claim).get<std::string>();
  const auto *visitor = migration_.visitor(id);
  if (visitor && visitor->permitted && visitor->primary_id == primary) return true;
  if (primary.empty() || !visitor || visitor->primary_id != primary || message.transaction_id.empty() ||
      held_authorizations_.contains(id)) {
    event("service_authorization_refused", {{"user_id", id}, {"reason", "migration not permitted"}});
    response.status_code = 403;
    response.headers = {{"Warning", warning_value(warn(Warning::service_authorisation_failed))}};
    return false;
  }
  held_authorizations_[id] = {monotonic_ms() + permission_wait_ms,
                              [this, transaction = message.transaction_id, resume = std::move(resume)] {
                                SipResponse answer;
                                answer.status_code = 200;
                                try {
                                  resume(answer);
                                } catch (const std::exception &error) {
                                  event("sip_request_rejected", {{"method", "PUBLISH"}, {"reason", error.what()}});
                                  answer = {};
                                  answer.status_code = 403;
                                }
                                sip_.respond(transaction, answer);
                              }};
  response.deferred = true;
  return false;
}

//------------------------------------------------------------------------------
// The user is authorised for the service here. A partner's user: that system is told (TS 24.379 clause 7A.3.6), again
// after the next authorisation unless it took the notice. A user of this system who had migrated is back: the partner
// system is told that the user is deauthorised there (clause 7A.6.2).
void McServer::migration_authorized(const std::string &id) {
  if (const auto *visitor = migration_.visitor(id); visitor && visitor->permitted && !visitor->notified) {
    McpttInfo notice;
    notice.primary_mcvideo_id = visitor->primary_id;
    notice.partner_mcvideo_id = id;
    notice.service = {{"req-type", authorized_notice}, {"mc-service-auth-result", "true"}};
    send_migration(visitor->partner, notice, [this, id](int status) {
      const auto *told = migration_.visitor(id);
      if (status >= 300 || !told) return;
      auto user = *told;
      user.notified = true;
      migration_.set_visitor(id, user);
    });
  }
  if (const auto mark = migration_.returned(id)) {
    event("migrated_user_returned", {{"user_id", id}, {"partner", mark->partner}});
    send_deauthorization(id, *mark);
  }
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.2: the migration service deauthorization notification to the system the user was in.
void McServer::send_deauthorization(const std::string &id, const MigratedUser &mark) {
  if (!is_partner(mark.partner)) return; // no longer a partner of this system
  McpttInfo notice;
  notice.primary_mcvideo_id = id;
  notice.partner_mcvideo_id = mark.partner_id;
  notice.service = {{"req-type", deauthorization}};
  send_migration(mark.partner, notice);
}

//------------------------------------------------------------------------------
// The SIP MESSAGEs of migration from a partner's server. Each names a user of the one system and an account of the
// other: the partner speaks for its own side only. False for any other request.
bool McServer::migration_message(const SipMessage &message, const std::string &peer, SipResponse &response) {
  if (message.method != "MESSAGE" || !is_partner(peer)) return false;
  const auto parts = parts_of(message);
  if (std::none_of(parts.begin(), parts.end(), [this](const auto &part) { return part.content_type == svc_.info_mime; }))
    return false;
  const auto info = message_info(message, svc_);
  const auto request = element(info, "req-type"), answer = element(info, "resp-type");
  if (request != authorization_request && request != deauthorization && request != authorized_notice &&
      answer != authorization_response)
    return false;
  // The requests name the primary ID in the request URI element (clauses 7A.3.3 and 7A.6.1), the
  // notices in <primary-mcptt-id> or <primary-mcvideo-id>.
  const auto primary = info.primary_mcvideo_id.empty() ? info.request_uri : info.primary_mcvideo_id;
  const auto partner_id = info.partner_mcvideo_id;
  const auto own = uri_domain(session_service_);
  const bool ours = request == authorization_request || request == authorized_notice; // a user of this system
  if (uri_domain(ours ? primary : partner_id) != own || partner_of(ours ? partner_id : primary) != peer) {
    event("migration_message_refused", {{"partner", peer}, {"primary_id", primary}, {"partner_id", partner_id}});
    response.status_code = 403;
    return true;
  }
  if (request == authorization_request) {
    schedule([this, peer, primary, partner_id, index = element(info, "selected-user-profile-index")] {
      migration_permission(peer, primary, partner_id, index);
    });
    return true;
  }
  if (request == authorized_notice) {
    // Clause 7A.6.2 step 1. A user who is not marked is back already, or was never permitted: the partner learns it.
    if (migration_.authorized(primary, peer, partner_id))
      event("migrated_user_authorized", {{"user_id", primary}, {"partner", peer}, {"partner_id", partner_id}});
    else
      schedule([this, primary, mark = MigratedUser{peer, partner_id}] { send_deauthorization(primary, mark); });
    return true;
  }
  const auto *visitor = migration_.visitor(partner_id);
  if (!visitor || visitor->partner != peer || visitor->primary_id != primary) {
    response.status_code = 404;
    return true;
  }
  if (answer == authorization_response) {
    if (!visitor->permitted)
      schedule([this, partner_id, yes = element(info, "migration-auth-result") == "true"] {
        migration_decided(partner_id, yes, "the user's own system");
      });
    return true;
  }
  schedule([this, partner_id, primary] { migration_ended(partner_id, primary); });
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.1: whether a user of this system may migrate to the partner: the selected user profile of
// the service (TS 24.484 <MigratablePartnerMCPTTSystemInfo> or <MigratablePartnerMCVideoSystemInfo>) names it. The clause has no answer for a user who may not; the element
// <migration-auth-result> takes "false", which is sent. The service here ends once the partner takes the permission: one
// that no longer waits for it (404; a request that came late, the user being back meanwhile) leaves the user here.
void McServer::migration_permission(const std::string &partner, const std::string &id, const std::string &partner_id,
                                    const std::string &index) {
  bool permitted = false;
  std::string reason = "not in the user profile";
  try {
    const auto profile = internal("cms", std::string("/internal/user?") + svc_.id_claim + "=" + url_encode(id) +
                                             "&profile_index=" + url_encode(index));
    const auto systems = profile.value("migrate_to", Json::array());
    permitted = profile.value(svc_.id_claim, "") == id && std::find(systems.begin(), systems.end(), partner) != systems.end();
  } catch (const std::exception &error) {
    reason = error.what();
  }
  McpttInfo answer;
  answer.request_uri = id;
  answer.partner_mcvideo_id = partner_id;
  answer.service = {{"resp-type", authorization_response}, {"migration-auth-result", permitted ? "true" : "false"}};
  if (permitted) {
    event("user_migrated", {{"user_id", id}, {"partner", partner}, {"partner_id", partner_id}});
    const auto before = migration_.mark_away(id, {partner, partner_id});
    // Clause 7A.6.2: the user moved on from another partner system.
    if (before && (before->partner != partner || before->partner_id != partner_id)) send_deauthorization(id, *before);
    send_migration(partner, answer, [this, id, partner, partner_id](int status) {
      const auto *mark = migration_.away(id);
      if (!mark || mark->partner != partner || mark->partner_id != partner_id) return; // back, or moved on
      if (status >= 300) {
        if (mark->authorized) return; // the partner's notice says that the user is there
        migration_.returned(id);
        event("migration_withdrawn", {{"user_id", id}, {"partner", partner}, {"status", status}});
        return;
      }
      // The user is in one system at a time.
      if (auto *user = by_id(id)) remove_binding(users_.find(user->sip), "migrated");
    });
    return;
  }
  event("migration_not_permitted", {{"user_id", id}, {"partner", partner}, {"reason", reason}});
  send_migration(partner, answer);
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.3.7: the user's own system says that the user is no longer here: the mapping goes, the client is
// told, and with its answer, or without one in time, the service authorisation ends.
void McServer::migration_ended(const std::string &id, const std::string &primary) {
  migration_.forget_visitor(id);
  event("migration_ended", {{"user_id", id}, {"primary_id", primary}});
  const auto *user = by_id(id);
  if (!user) return;
  McpttInfo notice;
  notice.primary_mcvideo_id = primary;
  notice.partner_mcvideo_id = id;
  notice.service = {{"req-type", deauthorization}};
  sip_.request("MESSAGE", user_request_uri(*user), svc_.info_mime, service_info_xml_(notice),
               user_route(*user, {{"P-Asserted-Service", svc_.icsi},
                                  {"Accept-Contact", feature_accept()},
                                  {"Accept-Contact", icsi_accept()}}),
               [this, sip = user->sip, id](const SipResponse &response) {
                 if (response.status_code < 200) return;
                 schedule([this, sip, id] {
                   if (migration_.visitor(id)) return; // the user has come again meanwhile
                   if (const auto found = users_.find(sip); found != users_.end() && found->second.id == id)
                     remove_binding(found, "migration ended");
                 });
               });
}

//------------------------------------------------------------------------------
// TS 24.379 clause 11.1.1.3.2 step 4a) b): the forwarding of a private call to a migrated user: the MCPTT ID in the
// partner system, with its KMS URI (none for a partner without protection).
std::pair<CallForwarding, std::string> McServer::migrated_target(const MigratedUser &mark) const {
  CallForwarding forwarding;
  forwarding.condition = "migrated";
  forwarding.target = mark.partner_id;
  const auto partner = peers_.find(mark.partner);
  return {forwarding, partner == peers_.end() ? std::string{} : partner->second.kms_uri};
}

//------------------------------------------------------------------------------
// The service authorisations no partner system has answered in time are refused; the client may try again.
void McServer::migration_tick(std::uint64_t now) {
  std::vector<std::string> late;
  for (const auto &[id, held] : held_authorizations_)
    if (now >= held.deadline) late.push_back(id);
  for (const auto &id : late) migration_decided(id, false, "no answer from the user's own system");
}

//------------------------------------------------------------------------------
// Operator command "migration-clear <MC service ID>": a user who signed off in the partner system without coming back stays
// marked (nothing in TS 24.379 ends the mark but the user's return); this ends it.
void McServer::migration_clear(const std::string &id) {
  const auto mark = migration_.returned(id);
  event("migration_cleared", {{"user_id", id}, {"found", mark.has_value()}});
  if (mark) send_deauthorization(id, *mark);
}

} // namespace mcx
