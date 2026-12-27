//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The topology hiding of the MCPTT gateway server (src/gateway/topology.hpp).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clause 6.8, TS 33.180 V19.4.0 (Rel-19) clause 11.1.3, RFC 3261.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include "topology.hpp"

#include <cassert>
#include <iostream>
#include <stdexcept>
using namespace mcx;
using namespace mcx::gateway;

namespace {
const Names names{"sip:mcptt@a.test", "sip:partner-b@a.test", "sip:gateway@a.test", "sip:gateway@b.test"};

//------------------------------------------------------------------------------
// The URIs of the two systems and the session identities, both ways.
void uris() {
  Topology topology(names);
  assert(topology.translate(Side::internal, names.server) == names.own_outside);
  assert(topology.translate(Side::external, names.own_outside) == names.server);
  assert(topology.translate(Side::internal, names.partner_inside) == names.partner_outside);
  assert(topology.translate(Side::external, names.partner_outside) == names.partner_inside);
  assert(topology.translate(Side::internal, "sip:alice.mcptt@a.test") == "sip:alice.mcptt@a.test");

  // A session of this system's server: the partner sees an alias, with nothing of the session's own identifier.
  const std::string session = "sip:mcptt@a.test;mcptt-session=0123abcd";
  const auto outside = topology.translate(Side::internal, session);
  assert(outside.starts_with("sip:gateway@a.test;mcptt-session=") && outside.find("0123abcd") == outside.npos);
  assert(topology.translate(Side::internal, session) == outside);
  assert(topology.translate(Side::external, outside) == session);
  assert(topology.target(Side::external, outside) == session);

  assert(topology.target(Side::internal, names.partner_inside) == names.partner_outside);
  assert(topology.target(Side::external, names.own_outside) == names.server);
  assert(!topology.target(Side::external, names.server));
  assert(!topology.target(Side::external, "sip:gateway@a.test;mcptt-session=unknown"));
  assert(!topology.target(Side::internal, "sip:mcptt@c.test"));
}

//------------------------------------------------------------------------------
// The oldest aliases go beyond the limit.
void limit() {
  Topology topology(names, 2);
  const auto first = topology.translate(Side::internal, "sip:mcptt@a.test;mcptt-session=1");
  topology.translate(Side::internal, "sip:mcptt@a.test;mcptt-session=2");
  assert(topology.target(Side::external, first));
  topology.translate(Side::internal, "sip:mcptt@a.test;mcptt-session=3");
  assert(!topology.target(Side::external, first));
}

//------------------------------------------------------------------------------
// URIs inside a document: whole URIs only.
void documents() {
  Topology topology(names);
  const auto text = topology.rewrite(
      Side::internal, "<a uri=\"sip:mcptt@a.test;mcptt-session=77\">sip:mcptt@a.test</a><b>sip:mcptt@a.testing</b>"
                      "<c>sip:partner-b@a.test</c><d>sip:mcptt@a.test:5061</d>");
  assert(text.find("mcptt-session=77") == text.npos);
  assert(text.find(">sip:gateway@a.test</a><b>sip:mcptt@a.testing</b><c>sip:gateway@b.test</c><d>sip:mcptt@a.test:5061</d>") !=
         text.npos);
  assert(topology.rewrite(Side::external, text.substr(0, text.find("<b>"))) ==
         "<a uri=\"sip:mcptt@a.test;mcptt-session=77\">sip:mcptt@a.test</a>");
  assert(topology.rewrite(Side::internal, "") == "");
}

//------------------------------------------------------------------------------
// The header fields, a Contact, a Warning.
void headers() {
  const auto passed = passed_headers({{"Via", "SIP/2.0/TLS 10.0.0.1"}, {"Record-Route", "<sip:mcptt-server>"},
                                      {"Contact", "<sip:mcptt-server:5061>"}, {"P-Asserted-Identity", "<sip:mcptt@a.test>"},
                                      {"Call-ID", "x"}, {"User-Agent", "y"}, {"resource-priority", "mcpttp.5"},
                                      {"Supported", "timer, 100rel"}});
  assert(passed.size() == 2 && passed[0].value == "mcpttp.5" && passed[1].value == "100rel");
  // RFC 5318: the members of a constituent group, for trusted mutual aid (TS 24.379 clause 10.1.1.5.2.2 step 5).
  assert(passed_headers({{"P-Refused-URI-List", "<cid:list@a.test>"}}).size() == 1);
  assert(uri_of("<sip:a@b;x=1>;isfocus") == "sip:a@b;x=1" && parameters_of("<sip:a@b;x=1>;isfocus") == ";isfocus");
  assert(uri_of("sip:a@b;tag=1") == "sip:a@b" && parameters_of("sip:a@b;tag=1").empty());
  assert(own_warning("399 mcptt-server.a.test \"110 user declined the call invitation\"", "gw.a.test") ==
         "399 gw.a.test \"110 user declined the call invitation\"");
  assert(own_warning("399 one \"a\", 399 two \"b\"", "gw") == "399 gw \"a\", 399 gw \"b\"");
}

//------------------------------------------------------------------------------
// TS 24.379 clause 6.8.4: sensitive elements removed.
void sensitive() {
  const std::string xml = "<i:info xmlns:i=\"urn:x\"><i:alias>sip:chief@a.test</i:alias><i:user alias=\"z\">u</i:user></i:info>";
  const auto cleaned = without_elements(xml, {"alias"});
  assert(cleaned.find("chief") == cleaned.npos && cleaned.find("\"z\"") == cleaned.npos);
  assert(cleaned.find(">u</i:user>") != cleaned.npos);
  assert(without_elements(xml, {"other"}) == xml && without_elements(xml, {}) == xml);
  bool refused = false;
  try {
    (void)without_elements("<alias>", {"alias"});
  } catch (const std::exception &) {
    refused = true;
  }
  assert(refused);
}
} // namespace

//------------------------------------------------------------------------------
int main() {
  uris();
  limit();
  documents();
  headers();
  sensitive();
  bool refused = false;
  try {
    Topology same({"sip:a@a", "sip:a@a", "sip:b@a", "sip:b@b"});
  } catch (const std::invalid_argument &) {
    refused = true;
  }
  assert(refused);
  std::cout << "gateway topology tests passed\n";
}
