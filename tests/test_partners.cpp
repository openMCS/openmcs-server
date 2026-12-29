//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems of an MC server (src/server/parts/partners.hpp): the configuration, the partner of an ID, and
// the requests a partner may send.
//
// Specifications: TS 23.280 V19.10.1 (Rel-19), TS 24.379 V19.7.0 (Rel-19), RFC 3261.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include "parts/partners.hpp"

#include <cassert>
#include <iostream>
#include <stdexcept>
using namespace mcx;

namespace {
//------------------------------------------------------------------------------
// Helper: a partner table with b.test.
PeerMap table() {
  return configured_partners({{"partners",
                               {{"B.test",
                                 {{"host", "127.0.0.1"},
                                  {"service_uri", "sip:mcptt@b.test"},
                                  {"user_policy", {{"private_call", {{"emergency_any", true}}}, {"group_call", {{"alert", false}}}}}}}}}},
                             "a.test", false);
}

//------------------------------------------------------------------------------
// Helper: whether the configuration is refused.
bool refused(const Json &configuration) {
  try {
    (void)configured_partners(configuration, "a.test", false);
  } catch (const std::exception &) {
    return true;
  }
  return false;
}

//------------------------------------------------------------------------------
// RFC 3261 sections 19.1.1 and 19.1.4: the host of a SIP URI, compared without case.
void Section_19_1_UriDomain() {
  assert(uri_domain("sip:bob@B.Test") == "b.test");
  assert(uri_domain("sips:bob;x=a.test@b.test:5061;transport=tls") == "b.test");
  assert(uri_domain("sip:b.test") == "b.test");
  assert(uri_domain("tel:+123").empty() && uri_domain("").empty());
}

//------------------------------------------------------------------------------
// TS 23.280 clause 10.14: the partners of the configuration, by domain.
void Clause_10_14_Partners() {
  const auto partners = table();
  assert(partners.size() == 1 && partners.at("b.test").controlling && partners.at("b.test").domain == "b.test");
  const auto &policy = partners.at("b.test").user_policy;
  assert(policy.at("private_call").at("emergency_any") == true);
  // In a group call the group document decides, unless the partner's policy says less.
  assert(policy.at("group_call").at("emergency") == true && policy.at("group_call").at("alert") == false);
  // Requests about another user: the right was checked in the user's own system.
  assert(policy.at("group_call").at("remote_init") == true && policy.at("private_call").at("transfer") == true);
  assert(policy.at("affiliate_others") == true && policy.at("request_affiliated_groups") == true);
  // A user of the partner's in an ad hoc group call or with a functional alias of this system: likewise.
  assert(policy.at("adhoc_call").at("modify") == true && policy.at("functional_alias_takeover") == true);
  // The criteria of an ad hoc group call that name no group of the partner's stay here unless configured.
  assert(!partners.at("b.test").adhoc_criteria);
  assert(configured_partners({{"partners",
                               {{"b.test",
                                 {{"host", "127.0.0.1"}, {"service_uri", "sip:mcptt@b.test"}, {"adhoc_criteria", true}}}}}},
                             "a.test", false)
             .at("b.test")
             .adhoc_criteria);
  assert(configured_partners(Json::object(), "a.test", false).empty());
  assert(refused({{"partners", {{"a.test", {{"host", "x"}, {"service_uri", "sip:x@a.test"}}}}}}));
  assert(refused({{"partners", Json::array({1})}}));
  // TS 24.379 clause 10.1.1.5.2.2 steps 4 and 5: no mutual aid unless configured.
  const auto aid = [](const char *value) {
    return Json{{"partners",
                 {{"b.test", {{"host", "127.0.0.1"}, {"service_uri", "sip:mcptt@b.test"}, {"mutual_aid", value}}}}}};
  };
  assert(partners.at("b.test").mutual_aid == ServicePeer::MutualAid::none);
  assert(configured_partners(aid("trusted"), "a.test", false).at("b.test").mutual_aid == ServicePeer::MutualAid::trusted);
  assert(configured_partners(aid("groups"), "a.test", false).at("b.test").mutual_aid == ServicePeer::MutualAid::groups);
  assert(refused(aid("full")));
  assert(partner_of(partners, "sip:bob@b.test") == "b.test");
  assert(partner_of(partners, "sip:bob@sub.b.test").empty() && partner_of(partners, "sip:alice@a.test").empty());
  PeerMap own;
  own["b.test"].host = "127.0.0.1"; // a server of this system that is named as a domain is no partner
  assert(partner_of(own, "sip:bob@b.test").empty());
}

//------------------------------------------------------------------------------
// The MCData server's partners: the profile of their users in the form of its own users' ("mcdata"), less what is
// configured.
void Clause_10_14_MCDataPolicy() {
  const auto partners = configured_partners({{"partners",
                                              {{"b.test",
                                                {{"host", "127.0.0.1"},
                                                 {"service_uri", "sip:mcdata@b.test"},
                                                 {"user_policy", {{"emergency_group", false}}}}}}}},
                                            "a.test", false, Service::mcdata);
  const auto &policy = partners.at("b.test").user_policy;
  assert(policy.at("transmit_data") == true && policy.at("emergency_alert") == true && policy.at("adhoc") == true);
  assert(policy.at("emergency_group") == false && !policy.contains("group_call"));
  // The status of another user's functional aliases (TS 24.282 clause 22.2.2.2.4 step 4), which an operator can withdraw.
  assert(policy.at("functional_alias_query") == true);
  const auto withdrawn = configured_partners({{"partners",
                                               {{"b.test",
                                                 {{"host", "127.0.0.1"},
                                                  {"service_uri", "sip:mcdata@b.test"},
                                                  {"user_policy", {{"functional_alias_query", false}}}}}}}},
                                             "a.test", false, Service::mcdata);
  assert(withdrawn.at("b.test").user_policy.at("functional_alias_query") == false);
}

//------------------------------------------------------------------------------
// TS 23.280 clause 10.14: a partner asserts its server's PSI and speaks for its own users, or for the members of a
// group homed there.
void Clause_10_14_RequestRefusal() {
  const auto partners = table();
  const auto &partner = partners.at("b.test");
  McpttInfo info;
  info.calling_user = "sip:bob@b.test";
  assert(!partner_request_refusal(partner, "sip:mcptt@b.test", info.calling_user, info.calling_group));
  assert(partner_request_refusal(partner, "sip:mcptt@a.test", info.calling_user, info.calling_group));
  assert(partner_request_refusal(partner, "", info.calling_user, info.calling_group));
  info.calling_user = "sip:alice@a.test";
  assert(partner_request_refusal(partner, "sip:mcptt@b.test", info.calling_user, info.calling_group));
  info.calling_group = "sip:shared@a.test";
  assert(partner_request_refusal(partner, "sip:mcptt@b.test", info.calling_user, info.calling_group));
  info.calling_group = "sip:shared@b.test";
  assert(!partner_request_refusal(partner, "sip:mcptt@b.test", info.calling_user, info.calling_group));
  // TS 24.379 clause 16: a regroup request names the user who asked, of either system.
  info.calling_group.clear();
  SipMessage message;
  message.method = "MESSAGE";
  message.parts = {{mcptt_service.info_mime, ""}};
  assert(!regroup_request(message, mcptt_service));
  message.parts.push_back({regroup_mime_of(mcptt_service), ""});
  assert(regroup_request(message, mcptt_service) && !regroup_request(message, mcvideo_service));
  assert(!partner_request_refusal(partner, "sip:mcptt@b.test", info.calling_user, info.calling_group, true));
  assert(partner_request_refusal(partner, "sip:mcptt@a.test", info.calling_user, info.calling_group, true));
  message.method = "INVITE";
  assert(!regroup_request(message, mcptt_service));
}

//------------------------------------------------------------------------------
// The media address towards a partner: of the route to it, or the configured one.
void MediaAddress() {
  auto partner = table().at("b.test");
  assert(partner_media_address(partner) == "127.0.0.1");
  partner.advertise = "192.0.2.7";
  assert(partner_media_address(partner) == "192.0.2.7");
}

//------------------------------------------------------------------------------
// TS 24.379 clause 6.8: two partners behind one gateway: one address, told apart by the asserted URI, one SPK.
void OneGateway() {
  const Json spk = {{"id", 0x30000001}, {"key", std::string(32, 'a')}, {"rand", std::string(32, 'b')}};
  const auto partners = configured_partners(
      {{"partners",
        {{"b.test", {{"host", "127.0.0.1"}, {"service_uri", "sip:partner-b@a.test"}, {"spk", spk}}},
         {"c.test", {{"host", "127.0.0.1"}, {"service_uri", "sip:partner-c@a.test"}, {"spk", spk}}}}}},
      "a.test", false);
  assert(peer_at(partners, "127.0.0.1", "<sip:partner-c@a.test>") == "c.test");
  assert(peer_at(partners, "127.0.0.1", "<sip:partner-b@a.test>") == "b.test");
  assert(peer_at(partners, "127.0.0.1", "<sip:other@a.test>") == "b.test" && peer_at(partners, "127.0.0.1", "") == "b.test");
  assert(peer_at(partners, "127.0.0.2", "<sip:partner-c@a.test>").empty());
  assert(partners.at("b.test").spk && partners.at("b.test").spk == partners.at("c.test").spk);
}
} // namespace

int main() {
  Section_19_1_UriDomain();
  Clause_10_14_Partners();
  Clause_10_14_MCDataPolicy();
  Clause_10_14_RequestRefusal();
  MediaAddress();
  OneGateway();
  std::cout << "partner system tests passed\n";
}
