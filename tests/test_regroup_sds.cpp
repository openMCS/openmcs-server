//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Unit tests of the group standalone SDS on a regroup with a partner's groups (src/mcdata/regroup_sds.hpp): TS 24.282
// clauses 9.2.2.3.1, 9.2.2.4.2, 9.2.2.5.2 and 12.2.3.
#include "regroup_sds.hpp"

#undef NDEBUG
#include <cassert>
#include <string_view>

using namespace mcx::features;
using Json = nlohmann::json;

namespace {

const std::string own = "sip:operations@a.test", shared = "sip:shared@b.test", other = "sip:others@b.test",
                  third = "sip:third@c.test", regroup = "sip:regroup-1@a.test";

std::string partner_of(const std::string &group) {
  const auto domain = group.substr(group.find('@') + 1);
  return domain == "a.test" ? std::string{} : domain;
}

Json document() {
  return {{"id", own},
          {"mcdata",
           {{"members", Json::array({"sip:alice@a.test"})},
            {"allow_sds", true},
            {"sds_supported", true},
            {"transmit_members", Json::array({"sip:alice@a.test"})}}}};
}

//------------------------------------------------------------------------------
// Whether a sender is refused with the status and the number of the warning text.
bool refused(const Json &group, const char *warning, int status = 403, std::size_t size = 10, bool affiliated = true,
             bool constituent = true, const std::string &sender = "sip:alice@a.test") {
  const auto refusal = group_sds_refusal(group, sender, size, affiliated, constituent);
  return refusal && refusal->status == status && std::string_view(refusal->warning).starts_with(warning);
}

//------------------------------------------------------------------------------
// Clause 9.2.2.5.2 step 3 and clause 9.2.2.4.2 steps 6 c) to 6 j).
void Clause_9_2_2_5_2_GroupChecks() {
  auto group = document();
  assert(!group_sds_refusal(group, "sip:alice@a.test", 10, true, true));
  assert(refused(group, "116", 403, 10, true, true, "sip:bob@a.test"));
  assert(refused(group, "120", 403, 10, false));
  group["preconfigured_use_only"] = true;
  assert(refused(group, "167"));
  group = document();
  group["disabled"] = true;
  assert(refused(group, "115"));
  group = document();
  group["mcdata"]["allow_sds"] = false;
  assert(refused(group, "206"));
  group = document();
  group["mcdata"]["sds_supported"] = false;
  assert(refused(group, "207", 488));
  group = document();
  group["mcdata"]["transmit_members"] = Json::array();
  assert(refused(group, "201"));
  group = document();
  group["mcdata"]["max_request_bytes"] = 9;
  assert(refused(group, "208"));
  group = document();
  group["mcdata"]["max_sds_bytes"] = 9;
  assert(refused(group, "217"));
  // A regrouped group refuses a message of its own, its non-controlling function does not.
  group = document();
  group["regrouped"] = true;
  assert(refused(group, "148", 403, 10, true, false));
  assert(!group_sds_refusal(group, "sip:alice@a.test", 10, true, true));
}

//------------------------------------------------------------------------------
// Clause 9.2.2.3.1 step 4 a): through the function of the constituent group, between two systems only.
void Clause_9_2_2_3_1_FunctionAsked() {
  assert(sds_group_to_ask(regroup, shared, true) == shared);
  assert(sds_group_to_ask(regroup, "", true) == regroup);
  assert(sds_group_to_ask(regroup, own, false) == regroup);
}

//------------------------------------------------------------------------------
// Clause 9.2.2.4.2 steps 6 j) iii) and 6 l).
void Clause_9_2_2_4_2_ConstituentGroups() {
  const std::vector<std::string> groups{own, shared, other, third};
  assert(constituent_speaks(groups, shared, false) && !constituent_speaks(groups, "sip:alien@b.test", true));
  assert(constituent_speaks(groups, "", true) && !constituent_speaks(groups, "", false));
  assert((groups_to_address(groups, own, partner_of) == std::vector<std::string>{shared, other, third}));
  assert((groups_to_address(groups, shared, partner_of) == std::vector<std::string>{other, third}));
  assert(groups_to_address({own}, own, partner_of).empty());
}

//------------------------------------------------------------------------------
// Clause 12.2.3 step 5.
void Clause_12_2_3_WhoMayReport() {
  const std::set<std::string> recipients{"sip:bob@a.test"}, affiliated{"sip:bob@a.test", "sip:dave@b.test"};
  assert(may_report(recipients, nullptr, "sip:bob@a.test", false));
  assert(may_report(recipients, &affiliated, "sip:dave@b.test", true));
  assert(!may_report(recipients, nullptr, "sip:dave@b.test", true)); // not on a regroup with a partner
  assert(!may_report(recipients, &affiliated, "sip:erin@b.test", true));
  assert(!may_report({}, &affiliated, "sip:bob@a.test", false)); // a user served here is always a known recipient
}

} // namespace

int main() {
  Clause_9_2_2_5_2_GroupChecks();
  Clause_9_2_2_3_1_FunctionAsked();
  Clause_9_2_2_4_2_ConstituentGroups();
  Clause_12_2_3_WhoMayReport();
}
