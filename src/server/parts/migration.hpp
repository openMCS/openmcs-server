//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Migration to partner systems (TS 24.379, TS 24.281 and TS 24.282 clause 7A), for the servers of the three services: who
// has migrated (MigrationRegistry), the users of this system that are in a partner system and the users of partner systems
// that are here, kept in a file so that both survive a restart of the server; and the procedures (Migration).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 24.282 V19.7.0 (Rel-19), TS 23.280 V19.10.1
// (Rel-19).
#pragma once

#include "mcx/runtime.hpp"
#include "mcx/sip.hpp"

#include <functional>
#include <map>
#include <optional>
#include <string>

namespace mcx {
//------------------------------------------------------------------------------
// TS 24.379 clause 7A.6.1 step 2: a user of this system marked as having migrated: the partner system (its domain), the
// MCPTT ID there, and whether that system has told that the user is authorised there (clause 7A.6.2).
struct MigratedUser {
  std::string partner, partner_id;
  bool authorized = false;
};

//------------------------------------------------------------------------------
// TS 24.379 clauses 7A.3.3 and 7A.3.5: a partner system's user with an account here: the partner (its domain), the MCPTT
// ID there, whether that system permitted the migration, and whether it was told of the service authorisation (clause
// 7A.3.6). Before the permission: when it was asked for (monotonic, ms).
struct VisitingUser {
  std::string partner, primary_id;
  bool permitted = false, notified = false;
  std::uint64_t asked_at = 0;
};

//------------------------------------------------------------------------------
// Both, by the MCPTT ID in this system. Every change is written to the file (none: kept in memory only); a request
// that waits for its permission is not.
class MigrationRegistry {
public:
  // Reads the file, if there is one; throws when it cannot be read, as going on would lose who has migrated.
  void open(std::string path);

  [[nodiscard]] const std::map<std::string, MigratedUser> &away() const { return away_; }

  [[nodiscard]] const MigratedUser *away(const std::string &id) const;
  [[nodiscard]] const VisitingUser *visitor(const std::string &id) const;

  [[nodiscard]] std::size_t visitors() const { return visitors_.size(); }

  // Marks a user as migrated; returns the earlier mark, if any.
  std::optional<MigratedUser> mark_away(const std::string &id, MigratedUser user);
  // The partner system authorised the user; false when the user is not marked so.
  bool authorized(const std::string &id, const std::string &partner, const std::string &partner_id);
  // The user is back, or is no longer marked; returns the mark.
  std::optional<MigratedUser> returned(const std::string &id);

  void set_visitor(const std::string &id, VisitingUser user);
  bool forget_visitor(const std::string &id);

private:
  void save() const;

  std::string path_;
  std::map<std::string, MigratedUser> away_;
  std::map<std::string, VisitingUser> visitors_;
};

//------------------------------------------------------------------------------
// The content of the SIP MESSAGEs of migration (clauses 7A.3 and 7A.6), which each service has in elements of its own: the
// user's MC service ID in the primary and in the partner system; for a request the index of the selected user profile, for
// a response whether the user may migrate.
struct MigrationMessage {
  // <request-type> or <response-type> (MCPTT and MCVideo: <req-type>, <resp-type>).
  static constexpr const char *request = "migration-service-authorization-request";
  static constexpr const char *response = "migration-service-authorization-response";
  static constexpr const char *authorized = "mc-service-authorisation-notify-request";
  static constexpr const char *deauthorized = "migration-service-deauthorization-notification";

  static bool known(std::string_view type) {
    return type == request || type == response || type == authorized || type == deauthorized;
  }

  std::string type, primary_id, partner_id, profile_index;
  bool permitted = false;
};

//------------------------------------------------------------------------------
// The procedures of clause 7A at the server of one service: as the partner server, which asks the user's own system before
// it serves the user, and as the primary server, which permits it, marks the user as migrated and tells the partner when
// the user is back or has moved on. Each service's server knows its own users only. Clause 7A is the same in the three
// specifications, but that TS 24.281 has the deauthorization notification in clause 7A.6.3 and the others in 7A.6.2.
class Migration : public MigrationRegistry {
public:
  struct Hooks {
    // The partner system of an MC service ID, by its domain; empty for none.
    std::function<std::string(const std::string &id)> partner_of;
    std::function<bool(const std::string &partner)> is_partner;
    // A SIP MESSAGE to the PSI of the partner's server of this service (or of the gateway that stands for it), and the
    // final status of its answer.
    std::function<void(const std::string &partner, const MigrationMessage &message, std::function<void(int)> done)> send;
    // The same to a served user's client; `done` with its answer or without one in time. False when the user is not served.
    std::function<bool(const std::string &id, const MigrationMessage &message, std::function<void()> done)> tell_client;
    // The user's record at the CMS, with the selected user profile active; throws without one.
    std::function<Json(const std::string &id, const std::string &profile_index)> profile;
    // The claims of a valid access token for this service.
    std::function<std::optional<Json>(const std::string &token)> claims;
    std::function<void(std::function<void()> task)> schedule;
    // The refusal of a service authorisation, and the late answer to one that waited.
    std::function<SipResponse(const std::string &id)> refusal;
    std::function<void(const std::string &transaction, const SipResponse &response)> respond;
    // The service authorisation of a user here ends.
    std::function<void(const std::string &id, const char *reason)> end_service;
  };

  // domain: this system's. id_claim: the claim with the user's ID of this service ("mcptt_id"); its ID in the primary
  // system is in "primary_<id_claim>".
  void setup(std::string domain, std::string id_claim, Hooks hooks);

  bool registered(const std::string &identity, const std::string &access_token, const std::string &primary_id,
                  const std::string &profile_index);
  bool admits(const Json &claims, const std::string &transaction, SipResponse &response,
              std::function<void(SipResponse &)> resume);
  void user_authorized(const std::string &id);
  std::optional<int> received(const MigrationMessage &message, const std::string &peer);
  void tick(std::uint64_t now);
  void clear(const std::string &id);

private:
  // A service authorisation of a partner's user that waits for the permission of the user's own system.
  struct Held {
    std::uint64_t deadline = 0;
    std::function<void()> resume;
  };

  void send(const std::string &partner, const MigrationMessage &message, std::function<void(int)> done = {});
  void decided(const std::string &id, bool permitted, const std::string &reason);
  void deauthorize(const std::string &id, const MigratedUser &mark);
  void permission(const std::string &partner, const MigrationMessage &request);
  void ended(const std::string &id, const std::string &primary);

  std::string domain_, id_claim_, primary_claim_;
  Hooks hooks_;
  std::map<std::string, Held> held_; // by the MC service ID here
};
} // namespace mcx
