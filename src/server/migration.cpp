//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Migration of an MCPTT or MCVideo user to a partner system (TS 24.379 and TS 24.281 clause 7A): what the shared procedures
// (parts/migration.hpp) need of this server, and their messages in the service information of the two services. A user
// migrates with both services, each server knowing its own.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19), TS 33.180
// V19.4.0 (Rel-19).

#include "server.hpp"

#include "parts/partners.hpp"

#include <algorithm>

namespace mcx {

//------------------------------------------------------------------------------
// Helper: a service element of the service information; empty without one.
static std::string element(const McpttInfo &info, const char *name) {
  const auto found = info.service.find(name);
  return found == info.service.end() ? std::string{} : found->second;
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.3, 7A.3.6, 7A.6.1 and 7A.6.2: the service information of a message. The request and its response
// name the primary ID in the request URI element, the notices in <primary-mcptt-id> or <primary-mcvideo-id>.
static McpttInfo migration_info(const MigrationMessage &message) {
  McpttInfo info;
  const bool asks = message.type == MigrationMessage::request, answers = message.type == MigrationMessage::response;
  (asks || answers ? info.request_uri : info.primary_mcvideo_id) = message.primary_id;
  info.partner_mcvideo_id = message.partner_id;
  info.service[answers ? "resp-type" : "req-type"] = message.type;
  if (asks) info.service["selected-user-profile-index"] = message.profile_index;
  if (answers) info.service["migration-auth-result"] = message.permitted ? "true" : "false";
  if (message.type == MigrationMessage::authorized) info.service["mc-service-auth-result"] = "true";
  return info;
}

//------------------------------------------------------------------------------
// Helper: the procedures get this server's partners, users and CMS.
void McServer::migration_setup() {
  Migration::Hooks hooks;
  hooks.partner_of = [this](const std::string &id) { return partner_of(id); };
  hooks.is_partner = [this](const std::string &name) { return is_partner(name); };
  hooks.send = [this](const std::string &partner, const MigrationMessage &message, std::function<void(int)> done) {
    auto headers = relayed_to(partner);
    headers.push_back({"P-Asserted-Service", svc_.icsi});
    sip_.request("MESSAGE", peers_.at(partner).service_uri, svc_.info_mime, service_info_xml_(migration_info(message)),
                 headers, [done = std::move(done)](const SipResponse &response) { done(response.status_code); });
  };
  hooks.tell_client = [this](const std::string &id, const MigrationMessage &message, std::function<void()> done) {
    const auto *user = by_id(id);
    if (!user) return false;
    sip_.request("MESSAGE", user_request_uri(*user), svc_.info_mime, service_info_xml_(migration_info(message)),
                 user_route(*user, {{"P-Asserted-Service", svc_.icsi},
                                    {"Accept-Contact", feature_accept()},
                                    {"Accept-Contact", icsi_accept()}}),
                 [done = std::move(done)](const SipResponse &response) {
                   if (response.status_code >= 200) done();
                 });
    return true;
  };
  hooks.profile = [this](const std::string &id, const std::string &index) {
    return internal("cms", std::string("/internal/user?") + svc_.id_claim + "=" + url_encode(id) +
                               "&profile_index=" + url_encode(index));
  };
  hooks.claims = [this](const std::string &token) { return tokens_.verify(token, svc_); };
  hooks.schedule = [this](std::function<void()> task) { schedule(std::move(task)); };
  hooks.refusal = [this](const std::string &) {
    SipResponse response;
    response.status_code = 403;
    response.headers = {{"Warning", warning_value(warn(Warning::service_authorisation_failed))}};
    return response;
  };
  hooks.respond = [this](const std::string &transaction, const SipResponse &response) {
    sip_.respond(transaction, response);
  };
  hooks.end_service = [this](const std::string &id, const char *reason) {
    if (const auto *user = by_id(id)) remove_binding(users_.find(user->sip), reason);
  };
  migration_.setup(uri_domain(session_service_), svc_.id_claim, std::move(hooks));
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.2 and 7A.3.3: the client's REGISTER (its opened parts); false when it is no migration request.
bool McServer::migration_register(const std::string &identity, const SipMessage &opened) {
  const auto info = message_info(opened, svc_);
  return migration_.registered(identity, info.access_token, info.request_uri, element(info, "selected-user-profile-index"));
}

//------------------------------------------------------------------------------
// The SIP MESSAGEs of migration from a partner's server. False for any other request.
bool McServer::migration_message(const SipMessage &message, const std::string &peer, SipResponse &response) {
  if (message.method != "MESSAGE" || !is_partner(peer)) return false;
  const auto parts = parts_of(message);
  if (std::none_of(parts.begin(), parts.end(), [this](const auto &part) { return part.content_type == svc_.info_mime; }))
    return false;
  const auto info = message_info(message, svc_);
  const auto request = element(info, "req-type");
  const auto status = migration_.received(
      {request.empty() ? element(info, "resp-type") : request,
       info.primary_mcvideo_id.empty() ? info.request_uri : info.primary_mcvideo_id, info.partner_mcvideo_id,
       element(info, "selected-user-profile-index"), element(info, "migration-auth-result") == "true"},
      peer);
  if (status) response.status_code = *status;
  return status.has_value();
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

} // namespace mcx
