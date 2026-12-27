//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Who has migrated (migration.hpp).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19).

#include "parts/migration.hpp"

#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <utility>

namespace mcx {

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

} // namespace mcx
