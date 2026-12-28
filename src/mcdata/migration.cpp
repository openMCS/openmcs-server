//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Migration of an MCData user to a partner system (TS 24.282 clause 7A): what the shared procedures (parts/migration.hpp)
// need of this server, their messages in the MCData information, and the one-to-one communications for a user who is away.
// The user migrates with MCPTT and MCVideo as well, whose servers know their own users; each service is permitted alone.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19), TS 33.180 V19.4.0 (Rel-19).

#include "data_server.hpp"

namespace mcx {
namespace {
//------------------------------------------------------------------------------
// TS 24.282 clauses 7A.3.3, 7A.3.6, 7A.6.1 and 7A.6.2: the MCData information of a message. The request and its response
// name the primary MCData ID in <mcdata-request-uri>, the notices in <primary-mcdata-id>.
mcdata::Info migration_info(const MigrationMessage &message) {
  mcdata::Info info;
  const bool asks = message.type == MigrationMessage::request, answers = message.type == MigrationMessage::response;
  (asks || answers ? info.request_uri : info.primary_id) = message.primary_id;
  info.partner_id = message.partner_id;
  (answers ? info.response_type : info.request_type) = message.type;
  if (asks) info.selected_profile_index = static_cast<unsigned>(std::stoul(message.profile_index));
  if (answers) info.migration_auth_result = message.permitted;
  if (message.type == MigrationMessage::authorized) info.service_auth_result = true;
  return info;
}
} // namespace

//------------------------------------------------------------------------------
// Helper: the procedures get this server's partners, users and CMS.
void DataServer::migration_setup() {
  Migration::Hooks hooks;
  hooks.partner_of = [this](const std::string &id) { return partner_of(id); };
  hooks.is_partner = [this](const std::string &name) { return is_partner(name); };
  hooks.send = [this](const std::string &partner, const MigrationMessage &message, std::function<void(int)> done) {
    sip_.request("MESSAGE", peers_.at(partner).service_uri, std::string(mcdata::info_mime),
                 mcdata::info_xml(migration_info(message)),
                 towards_peer(partner, {{"P-Asserted-Service", mcdata::icsi}}),
                 [done = std::move(done)](const SipResponse &response) { done(response.status_code); });
  };
  hooks.tell_client = [this](const std::string &id, const MigrationMessage &message, std::function<void()> done) {
    const auto *user = by_id(id);
    if (!user || !user->peer.empty()) return false;
    std::vector<BodyPart> parts{{std::string(mcdata::info_mime), mcdata::info_xml(migration_info(message))}};
    try {
      parts = seal_for(user->sip, std::move(parts));
    } catch (const CskExpired &error) { // TS 33.180 annex E.6.10: never in the clear
      csk_expired_not_sent(id, "message", error);
      done();
      return true;
    }
    const auto [type, body] = message_body(parts, "mcdata-" + random_id());
    sip_.request("MESSAGE", user->sip, type, body,
                 {{"P-Asserted-Service", mcdata::icsi},
                  {"Accept-Contact", "*;+g.3gpp.mcdata.sds;require;explicit"},
                  {"Accept-Contact", "*;+g.3gpp.icsi-ref=\"" + url_encode(mcdata::icsi) + "\";require;explicit"}},
                 [done = std::move(done)](const SipResponse &response) {
                   if (response.status_code >= 200) done();
                 });
    return true;
  };
  hooks.profile = [this](const std::string &id, const std::string &index) {
    return internal("cms", "/internal/user?mcdata_id=" + url_encode(id) + "&profile_index=" + url_encode(index));
  };
  hooks.claims = [this](const std::string &token) { return tokens_.verify(token, mcdata_service); };
  hooks.schedule = [this](std::function<void()> task) { pending_.push_back(std::move(task)); };
  hooks.refusal = [this](const std::string &id) {
    return reject(403, "101 service authorisation failed", id, "authorisation");
  };
  hooks.respond = [this](const std::string &transaction, const SipResponse &response) {
    sip_.respond(transaction, response);
  };
  hooks.end_service = [this](const std::string &id, const char *reason) {
    if (const auto *user = by_id(id); user && user->peer.empty()) {
      end_communications(id);
      remove_binding(users_.find(user->sip), reason);
    }
  };
  migration_.setup(uri_domain(service_uri_), mcdata_service.id_claim, std::move(hooks));
}

//------------------------------------------------------------------------------
// Helper: the media plane communications and IP connections of a user whose service here ends by migration. The client has
// left them before (clause 7A gives no order); this is for one that is gone without a word.
void DataServer::end_communications(const std::string &id) {
  std::vector<std::string> legs;
  for (const auto &[dialog, leg] : media_)
    if (leg->owner == id) legs.push_back(dialog);
  for (const auto &dialog : legs) end_media_leg(dialog);
  std::set<std::shared_ptr<IpconSession>> tunnels;
  for (const auto &[dialog, tunnel] : ipcons_)
    if (tunnel->originator == id || tunnel->target == id) tunnels.insert(tunnel);
  for (const auto &tunnel : tunnels) release_tunnel(tunnel, "User migration", "releases_server");
}

//------------------------------------------------------------------------------
// TS 24.282 clauses 7A.3.2 and 7A.3.3: whether the client's REGISTER (the bodies of its third-party REGISTER) is one for
// migration service authorisation, and its answer. The three elements are protected together or not at all (clause 7A.3.2
// step 3); its CSK upload is accepted for this request only, as the service authorisation that follows has its own.
std::optional<SipResponse> DataServer::migration_register(const std::string &identity, const SipMessage &request) {
  const auto *info_part = part(request, mcdata::info_mime);
  if (peers_.empty() || !info_part || info_part->body.find("selected-user-profile-index") == std::string::npos)
    return std::nullopt;
  const auto sealed = xmlsec::migration_protected(info_part->body, "mcdata");
  event("mcdata_migration_register", {{"user", identity}, {"protected", sealed ? Json(*sealed) : Json("partly")}});
  if (!sealed) {
    ++xml_refused_;
    return reject(403, "140 unable to decrypt XML content", identity, "migration");
  }
  std::optional<keying::KeyMessage> csk;
  std::string uploader, body = info_part->body;
  if (auto refused = authorise_csk(request, identity, body, csk, uploader)) return refused;
  const auto info = mcdata::parse_info(body);
  const auto index = info.selected_profile_index ? std::to_string(*info.selected_profile_index) : std::string{};
  if (!migration_.registered(identity, info.access_token, info.request_uri, index)) return std::nullopt;
  SipResponse response;
  response.status_code = 200;
  return response;
}

//------------------------------------------------------------------------------
// The SIP MESSAGEs of migration from a partner's server. Nothing for any other request.
std::optional<SipResponse> DataServer::migration_message(const mcdata::Info &info, const std::string &peer) {
  const auto status = migration_.received(
      {info.request_type.empty() ? info.response_type : info.request_type,
       info.primary_id.empty() ? info.request_uri : info.primary_id, info.partner_id,
       info.selected_profile_index ? std::to_string(*info.selected_profile_index) : std::string{},
       info.migration_auth_result == true},
      peer);
  if (!status) return std::nullopt;
  SipResponse response;
  response.status_code = *status;
  return response;
}

//------------------------------------------------------------------------------
// A one-to-one communication for a user who is not served here: 404 (Not Found); for one of this system who has migrated 480
// (Temporarily Unavailable) with warning 248, which TS 24.282 clause 24.3.2.1.2 step 2a) gives for an ad hoc group
// communication (for the one-to-one ones it gives nothing). The ID in the partner system is not named and nothing is
// forwarded: the sender learns at once that it did not arrive.
SipResponse DataServer::target_unavailable(const std::string &target, const std::string &user, const char *what) {
  if (!migration_.away(target)) return reject(404, "", user, what);
  event("mcdata_target_migrated", {{"user_id", target}, {"request", what}});
  return reject(480, "248 communication forwarding due to migration", user, what);
}

} // namespace mcx
