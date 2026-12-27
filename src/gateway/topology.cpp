//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The topology hiding of the MCPTT gateway server (topology.hpp).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clause 6.8, TS 33.180 V19.4.0 (Rel-19) clause 11.1.3, RFC 3261.

#include "topology.hpp"

#include "mcx/http.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <libxml/parser.h>
#include <libxml/tree.h>
#include <memory>
#include <regex>
#include <stdexcept>

namespace mcx::gateway {
namespace {
constexpr std::string_view session_marker = ";mcptt-session=";

//------------------------------------------------------------------------------
// Helper: whether a character continues a host name or a port, so that a URI does not end before it.
bool continues_host(char character) {
  return std::isalnum(static_cast<unsigned char>(character)) || character == '.' || character == '-' ||
         character == ':' || character == '_';
}

//------------------------------------------------------------------------------
// Helper: whether a character may stand in a session identifier (RFC 3261 section 25.1, paramchar without escapes).
bool session_character(char character) {
  return std::isalnum(static_cast<unsigned char>(character)) || std::string_view("-_.!~*'()+$").find(character) != std::string_view::npos;
}

//------------------------------------------------------------------------------
// Helper: the URI without its parameters.
std::string base_of(const std::string &uri) { return uri.substr(0, uri.find(';')); }
} // namespace

//------------------------------------------------------------------------------
Topology::Topology(Names names, std::size_t limit) : names_(std::move(names)), limit_(limit) {
  const std::array uris{names_.server, names_.partner_inside, names_.own_outside, names_.partner_outside};
  for (const auto &uri : uris)
    if (!(uri.starts_with("sip:") || uri.starts_with("sips:")) || uri.find_first_of(";?<> \t\r\n") != uri.npos)
      throw std::invalid_argument("a gateway URI is a SIP URI without parameters: " + uri);
  if (names_.server == names_.partner_inside || names_.own_outside == names_.partner_outside)
    throw std::invalid_argument("the two systems of an interconnection have different URIs");
}

//------------------------------------------------------------------------------
// Helper: the alias, on the side that sees it, of a session identity of the other side; the oldest beyond the limit go.
std::string Topology::alias(Side visible, const std::string &base, const std::string &real) {
  auto &aliases = alias_[at(visible)];
  if (const auto found = aliases.find(real); found != aliases.end()) return found->second;
  auto created = base + std::string(session_marker) + random_id();
  aliases[real] = created;
  real_[at(visible)][created] = real;
  auto &order = order_[at(visible)];
  order.push_back({created, real});
  if (order.size() > limit_) {
    aliases.erase(order.front().real);
    real_[at(visible)].erase(order.front().alias);
    order.pop_front();
  }
  return created;
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 6.8.2 step 3 and 6.8.3 step 3.
std::string Topology::translate(Side from, const std::string &uri) {
  if (const auto found = real_[at(from)].find(uri); found != real_[at(from)].end()) return found->second;
  const auto base = base_of(uri);
  const bool inside = from == Side::internal;
  const std::array pairs{std::pair{inside ? names_.server : names_.own_outside, inside ? names_.own_outside : names_.server},
                         std::pair{inside ? names_.partner_inside : names_.partner_outside,
                                   inside ? names_.partner_outside : names_.partner_inside}};
  for (const auto &[seen, other] : pairs) {
    if (base != seen) continue;
    return uri.find(session_marker) == uri.npos ? other : alias(opposite(from), other, uri);
  }
  return uri;
}

//------------------------------------------------------------------------------
std::optional<std::string> Topology::target(Side from, const std::string &request_uri) const {
  if (const auto found = real_[at(from)].find(request_uri); found != real_[at(from)].end()) return found->second;
  const bool inside = from == Side::internal;
  if (request_uri.find(session_marker) != request_uri.npos ||
      base_of(request_uri) != (inside ? names_.partner_inside : names_.own_outside))
    return std::nullopt;
  return inside ? names_.partner_outside : names_.server;
}

//------------------------------------------------------------------------------
std::string Topology::rewrite(Side from, std::string_view text) {
  const bool inside = from == Side::internal;
  const std::array seen{inside ? names_.server : names_.own_outside,
                        inside ? names_.partner_inside : names_.partner_outside};
  std::string result;
  std::size_t position = 0;
  while (position < text.size()) {
    // The first of the URIs from here on; the longer one when one starts with the other.
    auto next = text.npos;
    const std::string *found = nullptr;
    for (const auto &uri : seen) {
      auto start = text.find(uri, position);
      while (start != text.npos && start + uri.size() < text.size() && continues_host(text[start + uri.size()]))
        start = text.find(uri, start + 1);
      if (start != text.npos && (start < next || (start == next && uri.size() > found->size()))) {
        next = start;
        found = &uri;
      }
    }
    if (!found) break;
    result += text.substr(position, next - position);
    auto end = next + found->size();
    if (text.substr(end).starts_with(session_marker)) {
      end += session_marker.size();
      while (end < text.size() && session_character(text[end])) ++end;
    }
    result += translate(from, std::string(text.substr(next, end - next)));
    position = end;
  }
  result += text.substr(position);
  return result;
}

//------------------------------------------------------------------------------
std::string uri_of(std::string_view value) {
  const auto start = value.find('<');
  if (start == value.npos) {
    // RFC 3261 section 20: the parameters after an addr-spec without brackets are the header field's.
    const auto end = value.find_first_of("; \t,");
    return std::string(value.substr(0, end));
  }
  const auto end = value.find('>', start);
  return end == value.npos ? std::string{} : std::string(value.substr(start + 1, end - start - 1));
}

//------------------------------------------------------------------------------
std::string parameters_of(std::string_view value) {
  const auto end = value.find('>');
  if (end == value.npos || end + 1 >= value.size()) return {};
  const auto rest = value.substr(end + 1);
  return rest.starts_with(';') ? std::string(rest) : std::string{};
}

//------------------------------------------------------------------------------
std::vector<SipHeader> passed_headers(const std::vector<SipHeader> &headers) {
  static const std::set<std::string> names{
      "accept",       "accept-contact",     "alert-info",          "answer-mode",    "content-disposition",
      "event",        "expires",            "feature-caps",        "info-package",   "p-answer-state",
      "p-asserted-service", "p-refused-uri-list", "priority",      "priv-answer-mode",    "reason",         "recv-info",
      "refer-sub",    "refer-to",           "reject-contact",      "request-disposition", "resource-priority",
      "retry-after",  "sip-etag",           "sip-if-match",        "subscription-state",  "target-dialog",
      "warning"};
  std::vector<SipHeader> passed;
  bool reliable = false;
  for (const auto &header : headers) {
    std::string name = header.name;
    std::transform(name.begin(), name.end(), name.begin(),
                   [](unsigned char character) { return static_cast<char>(std::tolower(character)); });
    // RFC 6086, RFC 6665 and RFC 3841 compact forms: the SIP engine writes and reads the long names.
    if (names.contains(name)) passed.push_back(header);
    // RFC 3262: the support of reliable provisional responses; the engine writes the rest of Supported and Require.
    if ((name == "supported" || name == "require" || name == "k") && header.value.find("100rel") != std::string::npos)
      reliable = true;
  }
  if (reliable) passed.push_back({"Supported", "100rel"});
  return passed;
}

//------------------------------------------------------------------------------
std::string own_warning(std::string_view value, std::string_view host) {
  static const std::regex agent(R"((^|,\s*)(\d{3}) [^\s"]+ ")");
  return std::regex_replace(std::string(value), agent, "$1$2 " + std::string(host) + " \"");
}

namespace {
//------------------------------------------------------------------------------
// Helper: unlinks the elements and attributes of these names below (and including the attributes of) a node.
bool remove_below(xmlNode *node, const std::set<std::string> &names) {
  bool removed = false;
  for (auto *attribute = node->properties; attribute;) {
    auto *next = attribute->next;
    if (names.contains(reinterpret_cast<const char *>(attribute->name))) {
      xmlRemoveProp(attribute);
      removed = true;
    }
    attribute = next;
  }
  for (auto *child = node->children; child;) {
    auto *next = child->next;
    if (child->type == XML_ELEMENT_NODE) {
      if (names.contains(reinterpret_cast<const char *>(child->name))) {
        xmlUnlinkNode(child);
        xmlFreeNode(child);
        removed = true;
      } else
        removed = remove_below(child, names) || removed;
    }
    child = next;
  }
  return removed;
}
} // namespace

//------------------------------------------------------------------------------
std::string without_elements(const std::string &xml, const std::set<std::string> &names) {
  if (std::none_of(names.begin(), names.end(), [&](const auto &name) { return xml.find(name) != xml.npos; }))
    return xml;
  const std::unique_ptr<xmlDoc, decltype(&xmlFreeDoc)> document(
      xmlReadMemory(xml.data(), static_cast<int>(xml.size()), nullptr, nullptr,
                    XML_PARSE_NONET | XML_PARSE_NOERROR | XML_PARSE_NOWARNING),
      xmlFreeDoc);
  if (!document || xmlGetIntSubset(document.get()) || !xmlDocGetRootElement(document.get()))
    throw std::runtime_error("an XML body with content to remove cannot be read");
  if (!remove_below(xmlDocGetRootElement(document.get()), names)) return xml;
  xmlChar *text = nullptr;
  int size = 0;
  xmlDocDumpMemoryEnc(document.get(), &text, &size, "UTF-8");
  std::string result(reinterpret_cast<const char *>(text), static_cast<std::size_t>(size));
  xmlFree(text);
  return result;
}
} // namespace mcx::gateway
