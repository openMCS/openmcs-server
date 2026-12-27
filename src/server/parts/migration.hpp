//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Who has migrated (TS 24.379 clause 7A): the users of this system that are in a partner system, and the users of
// partner systems that are here, kept in a file so that both survive a restart of the server.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19).
#pragma once

#include "mcx/runtime.hpp"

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
} // namespace mcx
