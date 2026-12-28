//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Who has migrated, and the procedures of migration (migration.hpp).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 24.282 V19.7.0 (Rel-19), TS 23.280 V19.10.1
// (Rel-19).

#include "parts/migration.hpp"

#include "parts/partners.hpp"

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <utility>

namespace mcx {
namespace {
// How long a service authorisation waits for the answer of the user's own system: shorter than the SIP core's and the
// client's transactions (RFC 3261 timer F, 32 s).
constexpr std::uint64_t permission_wait_ms = 10000;
} // namespace

//------------------------------------------------------------------------------
// Helper: reads the file save() writes.
void MigrationRegistry::open(std::string path) {
  path_ = std::move(path);
  if (path_.empty() || !std::filesystem::exists(path_)) return;
  std::ifstream in(path_);
  try {
    const auto state = Json::parse(in);
    for (const auto &[id, user] : state.at("away").items())
      away_[id] = {user.at("partner"), user.at("partner_id"), user.at("authorized")};
    for (const auto &[id, user] : state.at("visitors").items())
      visitors_[id] = {user.at("partner"), user.at("primary_id"), true, user.at("notified"), 0};
  } catch (const std::exception &error) {
    throw std::runtime_error("migration state " + path_ + ": " + error.what());
  }
}

//------------------------------------------------------------------------------
// Helper: replaces the file whole. One that cannot be written is reported; the server goes on with what it holds.
void MigrationRegistry::save() const {
  if (path_.empty()) return;
  Json state{{"away", Json::object()}, {"visitors", Json::object()}};
  for (const auto &[id, user] : away_)
    state["away"][id] = {{"partner", user.partner}, {"partner_id", user.partner_id}, {"authorized", user.authorized}};
  for (const auto &[id, user] : visitors_)
    if (user.permitted)
      state["visitors"][id] = {{"partner", user.partner}, {"primary_id", user.primary_id}, {"notified", user.notified}};
  try {
    const std::filesystem::path path(path_);
    if (path.has_parent_path()) std::filesystem::create_directories(path.parent_path());
    const auto temp = path_ + ".tmp";
    std::ofstream out(temp, std::ios::trunc);
    std::filesystem::permissions(temp, std::filesystem::perms::owner_read | std::filesystem::perms::owner_write);
    out << state.dump(2) << '\n';
    out.close();
    if (!out) throw std::runtime_error("cannot write " + temp);
    std::filesystem::rename(temp, path);
  } catch (const std::exception &error) {
    event("migration_state_not_saved", {{"reason", error.what()}});
  }
}

//------------------------------------------------------------------------------
// Helper: the mark of a user of this system; null for none.
const MigratedUser *MigrationRegistry::away(const std::string &id) const {
  const auto found = away_.find(id);
  return found == away_.end() ? nullptr : &found->second;
}

//------------------------------------------------------------------------------
// Helper: a partner's user here; null for none.
const VisitingUser *MigrationRegistry::visitor(const std::string &id) const {
  const auto found = visitors_.find(id);
  return found == visitors_.end() ? nullptr : &found->second;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.1 step 2 a) to c).
std::optional<MigratedUser> MigrationRegistry::mark_away(const std::string &id, MigratedUser user) {
  std::optional<MigratedUser> before;
  if (const auto *mark = away(id)) before = *mark;
  away_[id] = std::move(user);
  save();
  return before;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.2 step 1.
bool MigrationRegistry::authorized(const std::string &id, const std::string &partner, const std::string &partner_id) {
  const auto found = away_.find(id);
  if (found == away_.end() || found->second.partner != partner || found->second.partner_id != partner_id) return false;
  if (!found->second.authorized) {
    found->second.authorized = true;
    save();
  }
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.2 (the deauthorization notification): the user is authorised in this system again.
std::optional<MigratedUser> MigrationRegistry::returned(const std::string &id) {
  const auto found = away_.find(id);
  if (found == away_.end()) return std::nullopt;
  auto mark = found->second;
  away_.erase(found);
  save();
  return mark;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.3.5 step 1.
void MigrationRegistry::set_visitor(const std::string &id, VisitingUser user) {
  visitors_[id] = std::move(user);
  save();
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.3.7 step 1.
bool MigrationRegistry::forget_visitor(const std::string &id) {
  if (!visitors_.erase(id)) return false;
  save();
  return true;
}

//------------------------------------------------------------------------------
// Helper: what this server is, and how the procedures reach its users, its partners and the CMS.
void Migration::setup(std::string domain, std::string id_claim, Hooks hooks) {
  domain_ = std::move(domain);
  id_claim_ = std::move(id_claim);
  primary_claim_ = "primary_" + id_claim_;
  hooks_ = std::move(hooks);
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.3, 7A.3.6, 7A.6.1 and 7A.6.2: a SIP MESSAGE to the partner's server.
void Migration::send(const std::string &partner, const MigrationMessage &message, std::function<void(int)> done) {
  hooks_.send(partner, message, [this, partner, type = message.type, done = std::move(done)](int status) {
    if (status < 200) return;
    event("migration_message_answered", {{"partner", partner}, {"kind", type}, {"status", status}});
    if (done) hooks_.schedule([done, status] { done(status); });
  });
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.2 and 7A.3.3: the client's REGISTER with the access token of this system's IdMS, the MC service ID
// in the primary system and the selected user profile index. The initial authorisation of step 1: the account the token
// names is that primary user's, whose system is a partner. Returns false for a REGISTER that is no migration request.
bool Migration::registered(const std::string &identity, const std::string &access_token, const std::string &primary_id,
                           const std::string &profile_index) {
  if (access_token.empty() || primary_id.empty() || profile_index.empty()) return false;
  const auto partner = hooks_.partner_of(primary_id);
  const auto claims = hooks_.claims(access_token);
  if (partner.empty() || !claims || claims->value("sip_uri", "") != identity ||
      claims->value("token_type", "") != "access" || claims->value(primary_claim_, "") != primary_id) {
    event("migration_refused", {{"user", identity}, {"primary_id", primary_id}, {"reason", "initial authorisation"}});
    return true;
  }
  const auto id = claims->at(id_claim_).get<std::string>();
  // A registration refreshed: the user's system has permitted it.
  if (const auto *known = visitor(id); known && known->permitted && known->primary_id == primary_id) return true;
  set_visitor(id, {partner, primary_id, false, false, monotonic_ms()});
  event("migration_requested", {{"user_id", id}, {"primary_id", primary_id}, {"partner", partner}});
  send(partner, {MigrationMessage::request, primary_id, id, profile_index}, [this, id](int status) {
    const auto *waiting = visitor(id);
    if (status >= 300 && waiting && !waiting->permitted)
      decided(id, false, "the partner system: " + std::to_string(status));
  });
  return true;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.3.5: the user's own system has answered (or cannot): the mapping is stored, or dropped, and the
// service authorisation that waited for it goes on.
void Migration::decided(const std::string &id, bool permitted, const std::string &reason) {
  const auto *known = visitor(id);
  if (!known) return;
  auto user = *known;
  event(permitted ? "migration_permitted" : "migration_refused",
        {{"user_id", id}, {"primary_id", user.primary_id}, {"partner", user.partner}, {"reason", reason}});
  if (permitted) {
    user.permitted = true;
    set_visitor(id, user);
  } else {
    forget_visitor(id);
  }
  const auto held = held_.find(id);
  if (held == held_.end()) return;
  const auto waiting = std::move(held->second);
  held_.erase(held);
  waiting.resume();
}

//------------------------------------------------------------------------------
// Whether the service authorisation of an account goes on now. That of a partner's user needs the permission of the
// user's own system: asked for already, the request is held until it comes (the client has no other word of it: the
// SIP core has answered its REGISTER, so the 200 (OK) of clause 7A.3.5 step 2 is the one to this request); not asked
// for, the client has not registered for migration (clause 7A.2.1), and it is refused; so is a partner's user whose
// account has no ID of this service in the primary system. resume: does the rest, and fills in the answer.
bool Migration::admits(const Json &claims, const std::string &transaction, SipResponse &response,
                       std::function<void(SipResponse &)> resume) {
  const auto primary = claims.value(primary_claim_, "");
  if (primary.empty() && claims.value("primary_mcptt_id", "").empty()) return true;
  const auto id = claims.at(id_claim_).get<std::string>();
  const auto *known = visitor(id);
  if (known && known->permitted && known->primary_id == primary) return true;
  if (primary.empty() || !known || known->primary_id != primary || transaction.empty() || held_.contains(id)) {
    event("service_authorization_refused", {{"user_id", id}, {"reason", "migration not permitted"}});
    response = hooks_.refusal(id);
    return false;
  }
  held_[id] = {monotonic_ms() + permission_wait_ms, [this, id, transaction, resume = std::move(resume)] {
                 SipResponse answer;
                 answer.status_code = 200;
                 const auto *now = visitor(id);
                 try {
                   if (now && now->permitted)
                     resume(answer);
                   else
                     answer = hooks_.refusal(id);
                 } catch (const std::exception &error) {
                   event("sip_request_rejected", {{"method", "PUBLISH"}, {"reason", error.what()}});
                   answer = {};
                   answer.status_code = 403;
                 }
                 hooks_.respond(transaction, answer);
               }};
  response.deferred = true;
  return false;
}

//------------------------------------------------------------------------------
// The user is authorised for the service here. A partner's user: that system is told (TS 24.379 clause 7A.3.6), again
// after the next authorisation unless it took the notice. A user of this system who had migrated is back: the partner
// system is told that the user is deauthorised there (clause 7A.6.2).
void Migration::user_authorized(const std::string &id) {
  if (const auto *known = visitor(id); known && known->permitted && !known->notified)
    send(known->partner, {MigrationMessage::authorized, known->primary_id, id}, [this, id](int status) {
      const auto *told = visitor(id);
      if (status >= 300 || !told) return;
      auto user = *told;
      user.notified = true;
      set_visitor(id, user);
    });
  if (const auto mark = returned(id)) {
    event("migrated_user_returned", {{"user_id", id}, {"partner", mark->partner}});
    deauthorize(id, *mark);
  }
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.2: the migration service deauthorization notification to the system the user was in.
void Migration::deauthorize(const std::string &id, const MigratedUser &mark) {
  if (!hooks_.is_partner(mark.partner)) return; // no longer a partner of this system
  send(mark.partner, {MigrationMessage::deauthorized, id, mark.partner_id});
}

//------------------------------------------------------------------------------
// A SIP MESSAGE of migration from a partner's server. Each names a user of the one system and an account of the other: the
// partner speaks for its own side only. The status of the answer; nothing for any other request.
std::optional<int> Migration::received(const MigrationMessage &message, const std::string &peer) {
  if (!MigrationMessage::known(message.type) || !hooks_.is_partner(peer)) return std::nullopt;
  const auto &[type, primary, partner_id, index, permitted] = message;
  const bool ours = type == MigrationMessage::request || type == MigrationMessage::authorized; // a user of this system
  if (uri_domain(ours ? primary : partner_id) != domain_ || hooks_.partner_of(ours ? partner_id : primary) != peer) {
    event("migration_message_refused", {{"partner", peer}, {"primary_id", primary}, {"partner_id", partner_id}});
    return 403;
  }
  if (type == MigrationMessage::request) {
    hooks_.schedule([this, peer, message] { permission(peer, message); });
    return 200;
  }
  if (type == MigrationMessage::authorized) {
    // Clause 7A.6.2 step 1. A user who is not marked is back already, or was never permitted: the partner learns it.
    if (authorized(primary, peer, partner_id))
      event("migrated_user_authorized", {{"user_id", primary}, {"partner", peer}, {"partner_id", partner_id}});
    else
      hooks_.schedule([this, id = primary, mark = MigratedUser{peer, partner_id}] { deauthorize(id, mark); });
    return 200;
  }
  const auto *known = visitor(partner_id);
  if (!known || known->partner != peer || known->primary_id != primary) return 404;
  if (type == MigrationMessage::response) {
    if (!known->permitted)
      hooks_.schedule([this, id = partner_id, yes = permitted] { decided(id, yes, "the user's own system"); });
    return 200;
  }
  hooks_.schedule([this, id = partner_id, own = primary] { ended(id, own); });
  return 200;
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.1: whether a user of this system may migrate to the partner: the selected user profile of the
// service names it (TS 24.484 <MigratablePartnerMCPTTSystemInfo>, <MigratablePartnerMCVideoSystemInfo>,
// <MigratablePartnerMCDataSystemInfo>). The clause has no answer for a user who may not; the element
// <migration-auth-result> takes "false", which is sent. The service here ends once the partner takes the permission: one
// that no longer waits for it (404; a request that came late, the user being back meanwhile) leaves the user here.
void Migration::permission(const std::string &partner, const MigrationMessage &request) {
  const auto &id = request.primary_id, &partner_id = request.partner_id;
  bool permitted = false;
  std::string reason = "not in the user profile";
  try {
    const auto profile = hooks_.profile(id, request.profile_index);
    const auto systems = profile.value("migrate_to", Json::array());
    permitted = profile.value(id_claim_, "") == id && std::find(systems.begin(), systems.end(), partner) != systems.end();
  } catch (const std::exception &error) {
    reason = error.what();
  }
  const MigrationMessage answer{MigrationMessage::response, id, partner_id, {}, permitted};
  if (!permitted) {
    event("migration_not_permitted", {{"user_id", id}, {"partner", partner}, {"reason", reason}});
    return send(partner, answer);
  }
  event("user_migrated", {{"user_id", id}, {"partner", partner}, {"partner_id", partner_id}});
  const auto before = mark_away(id, {partner, partner_id});
  // Clause 7A.6.2: the user moved on from another partner system.
  if (before && (before->partner != partner || before->partner_id != partner_id)) deauthorize(id, *before);
  send(partner, answer, [this, id, partner, partner_id](int status) {
    const auto *mark = away(id);
    if (!mark || mark->partner != partner || mark->partner_id != partner_id) return; // back, or moved on
    if (status >= 300) {
      if (mark->authorized) return; // the partner's notice says that the user is there
      returned(id);
      event("migration_withdrawn", {{"user_id", id}, {"partner", partner}, {"status", status}});
      return;
    }
    hooks_.end_service(id, "migrated"); // the user is in one system at a time
  });
}

//------------------------------------------------------------------------------
// TS 24.379 clause 7A.3.7: the user's own system says that the user is no longer here: the mapping goes, the client is
// told, and with its answer, or without one in time, the service authorisation ends.
void Migration::ended(const std::string &id, const std::string &primary) {
  forget_visitor(id);
  event("migration_ended", {{"user_id", id}, {"primary_id", primary}});
  hooks_.tell_client(id, {MigrationMessage::deauthorized, primary, id}, [this, id] {
    hooks_.schedule([this, id] {
      if (!visitor(id)) hooks_.end_service(id, "migration ended"); // else the user has come again meanwhile
    });
  });
}

//------------------------------------------------------------------------------
// The service authorisations no partner system has answered in time are refused; the client may try again.
void Migration::tick(std::uint64_t now) {
  std::vector<std::string> late;
  for (const auto &[id, held] : held_)
    if (now >= held.deadline) late.push_back(id);
  for (const auto &id : late) decided(id, false, "no answer from the user's own system");
}

//------------------------------------------------------------------------------
// Operator command "migration-clear <MC service ID>": a user who signed off in the partner system without coming back stays
// marked (nothing in clause 7A ends the mark but the user's return); this ends it.
void Migration::clear(const std::string &id) {
  const auto mark = returned(id);
  event("migration_cleared", {{"user_id", id}, {"found", mark.has_value()}});
  if (mark) deauthorize(id, *mark);
}

} // namespace mcx
