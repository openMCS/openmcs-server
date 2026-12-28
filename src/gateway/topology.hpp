//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The topology hiding of the MCPTT gateway server between this MC system and one partner system: the addresses each
// side of the gateway sees in place of the other side's, in SIP header fields and XML bodies.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clause 6.8, TS 33.180 V19.4.0 (Rel-19) clause 11.1.3, RFC 3261.
#pragma once

#include "mcx/sip.hpp"

#include <cstddef>
#include <deque>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

namespace mcx::gateway {
//------------------------------------------------------------------------------
// The two sides of the gateway: this MC system's servers, and the partner systems.
enum class Side : std::size_t { internal = 0, external = 1 };

constexpr Side opposite(Side side) { return side == Side::internal ? Side::external : Side::internal; }
constexpr std::size_t at(Side side) { return static_cast<std::size_t>(side); }

//------------------------------------------------------------------------------
// The URIs of one interconnection (TS 24.379 clauses 6.8.2 step 3 and 6.8.3 step 3). In this system the server has its
// PSI (server) and knows the partner by a URI of the gateway (partner_inside). Between the systems each is known by the
// URI of its gateway (own_outside, partner_outside).
struct Names {
  std::string server, partner_inside, own_outside, partner_outside;
};

//------------------------------------------------------------------------------
// The translation of URIs between the sides. A session identity (a URI with the service's session_marker) gets an alias of the
// gateway's on the other side, which is translated back when that side uses it.
class Topology {
public:
  explicit Topology(Names names, std::size_t limit = 4096, std::string session_marker = ";mcptt-session=");

  [[nodiscard]] const Names &names() const { return names_; }

  // The other side's URI of a URI seen on the side: the one behind an alias, a new alias of a session identity, or the
  // URI that takes the place of one of names(); any other URI as it is.
  std::string translate(Side from, const std::string &uri);

  // Where a request with this Request-URI, received on the side, goes on the other side; nothing when the URI is
  // neither the gateway's own there nor an alias it gave.
  [[nodiscard]] std::optional<std::string> target(Side from, const std::string &request_uri) const;

  // A text (a header field value or an XML document) with every URI of names(), and every session identity of
  // theirs, translated.
  std::string rewrite(Side from, std::string_view text);

private:
  struct Alias {
    std::string alias, real;
  };

  Names names_;
  std::size_t limit_;
  std::string session_marker_;
  // By the side that sees the alias: alias -> the other side's URI, and back.
  std::map<std::string, std::string> real_[2], alias_[2];
  std::deque<Alias> order_[2];

  std::string alias(Side visible, const std::string &base, const std::string &real);
};

//------------------------------------------------------------------------------
// Helper: the URI of a name-addr or addr-spec (RFC 3261 section 20.10), and the header parameters after a name-addr.
std::string uri_of(std::string_view value);
std::string parameters_of(std::string_view value);

//------------------------------------------------------------------------------
// The header fields the gateway passes on: those of the service. All that names a host, a route or a dialog of the
// other side (Via, Route, Record-Route, Contact, From, To, Call-ID, P-Asserted-Identity, ...) is the gateway's own.
std::vector<SipHeader> passed_headers(const std::vector<SipHeader> &headers);

//------------------------------------------------------------------------------
// RFC 3261 section 20.43: a Warning header field value with the gateway as the agent of each warning (TS 24.379 clause
// 4.4.1: the agent is the host name of the server that gave it).
std::string own_warning(std::string_view value, std::string_view host);

//------------------------------------------------------------------------------
// TS 24.379 clause 6.8.4: the XML document without the elements and attributes of these local names. The document as
// it is when it has none of them; throws when it cannot be parsed.
std::string without_elements(const std::string &xml, const std::set<std::string> &names);
} // namespace mcx::gateway
