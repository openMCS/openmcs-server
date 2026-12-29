//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The gateway server (gateway.hpp): its configuration, whom it admits, the protection of each side, and what of a
// message is passed to the other side.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clause 6.8, TS 24.282 V19.7.0 (Rel-19) clause 6.8, TS 33.180 V19.4.0 (Rel-19) clauses 9.3 and 11.1.3, RFC 3261.

#include "gateway.hpp"

#include "mcx/http.hpp"
#include "mcx/warning.hpp"
#include "parts/partners.hpp"
#include "parts/program.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <stdexcept>

namespace mcx::gateway {
namespace {
constexpr std::uint64_t status_interval_ms = 1000;
// The session identities of a partner known at a time (Topology).
constexpr std::size_t session_limit = 4096;

//------------------------------------------------------------------------------
// Helper: the service of the gateway, "gateway.service": MCPTT unless it says "mcvideo" or "mcdata".
const ServiceProfile &service_of(const Json &cfg) {
  const auto name = cfg.at("gateway").value("service", std::string(mcptt_service.name));
  if (name == mcptt_service.name) return mcptt_service;
  if (name == mcvideo_service.name) return mcvideo_service;
  if (name == mcdata_service.name) return mcdata_service;
  throw std::runtime_error("gateway.service is mcptt, mcvideo or mcdata");
}

//------------------------------------------------------------------------------
// Helper: what the service information of a message says of the request: nothing when there is none that can be read.
struct RequestInfo {
  std::string session_type, calling_user, calling_group, associated_group;
};

RequestInfo service_info(const SipMessage &message, const ServiceProfile &service) {
  try {
    if (service.service != Service::mcdata) {
      const auto info = message_info(message, service);
      return {info.session_type, info.calling_user, info.calling_group, {}};
    }
    RequestInfo out;
    bool copy = false;
    for (const auto &part : message.parts) {
      if (part.content_type == mcdata::info_mime) {
        const auto info = mcdata::parse_info(part.body);
        out = {info.request_type, info.calling_user, info.calling_group, info.associated_group};
      }
      copy = copy || part.content_type == mcdata::store_copy_mime;
    }
    // The copy for the message store of a user of the other system may be of that user's own message.
    if (copy) out.calling_user.clear();
    return out;
  } catch (const std::exception &) {
    return {};
  }
}

//------------------------------------------------------------------------------
// Helper: an MCData Data signalling payload with the link to a file (TS 24.282 clause 15.2.13, content type FILEURL) naming
// `host` in place of the content server; the other system's content server takes from it the identifier and the name of
// the file only.
std::string with_file_host(const std::string &payload, const std::string &host) {
  const auto named = [&host](const std::string &url) {
    const auto start = url.find("://");
    const auto path = start == url.npos ? url.npos : url.find('/', start + 3);
    return path == url.npos ? url : url.substr(0, start + 3) + host + url.substr(path);
  };
  try {
    if (const auto type = mcdata::message_type(payload); type == mcdata::MessageType::FdSignalling) {
      auto fd = mcdata::decode_fd_signalling(payload);
      if (fd.file_url.empty()) return payload;
      fd.file_url = named(fd.file_url);
      return mcdata::encode(fd);
    } else if (type == mcdata::MessageType::FdHttpTermination) {
      auto termination = mcdata::decode_fd_http_termination(payload);
      if (termination.file_url.empty()) return payload;
      termination.file_url = named(termination.file_url);
      return mcdata::encode(termination);
    }
  } catch (const std::exception &) {
    // Not readable: the server it is for refuses it.
  }
  return payload;
}

//------------------------------------------------------------------------------
// Helper: "outgoing" or "incoming" of a partner: true, false, or {"session_types": [...]}.
DirectionPolicy policy_of(const Json &entry, const char *direction) {
  DirectionPolicy policy;
  if (!entry.contains(direction)) return policy;
  const auto &value = entry.at(direction);
  if (value.is_boolean())
    policy.allowed = value;
  else
    policy.session_types = value.at("session_types").get<std::set<std::string>>();
  return policy;
}

//------------------------------------------------------------------------------
// Helper: whether two host names are the same (RFC 4343: without case).
bool same_host(std::string_view one, std::string_view other) {
  return std::equal(one.begin(), one.end(), other.begin(), other.end(), [](unsigned char a, unsigned char b) {
    return std::tolower(a) == std::tolower(b);
  });
}
} // namespace

//------------------------------------------------------------------------------
bool DirectionPolicy::permits(const SipMessage &message, const ServiceProfile &service) const {
  if (!allowed) return false;
  return !session_types || message.method != "INVITE" ||
         session_types->contains(service_info(message, service).session_type);
}

//------------------------------------------------------------------------------
// The configuration: "sip", "tls" and "media" as of a server of the service for the internal side; "external" with its
// own three for the side of the partners; "gateway": {"service": service_of, "service_uri": this gateway's URI towards
// the partners, "server": {"host", "service_uri", "port", "spk"}, "partners": {domain: ...}} (setup_partner).
Gateway::Gateway(Json cfg, bool disable_tls)
    : cfg_(std::move(cfg)), service_(service_of(cfg_)), clear_(disable_tls), control_(cfg_.at("control_fifo")) {
  rules_ = mcdata_protection_rules(cfg_);
  if (service_.service != Service::mcdata) {
    rules_.protected_xml = [this](std::string_view type) {
      // TS 24.379 clause 6.6.2.4.1, as McServer::mcptt_xml_part.
      return type == service_.info_mime || type == resource_lists_mime || type == "application/pidf+xml" ||
             type == service_.location_mime || type == "application/conference-info+xml";
    };
    rules_.profile = &xmlsec::signalling_profile(service_.info_prefix);
    rules_.signalling_profile.reset();
  }
  const auto &gateway = cfg_.at("gateway");
  server_ = configured_peer("server", gateway.at("server"), disable_tls, service_.service == Service::mcvideo);
  for (const auto &[domain, entry] : gateway.at("partners").items()) setup_partner(domain, entry);
  if (partners_.empty()) throw std::runtime_error("a gateway has at least one partner");
  auto internal = cfg_;
  internal["sip"]["debug_core_uri"] = server_.route; // SIP without TLS (--disable-tls)
  setup_side(Side::internal, internal);
  auto external = cfg_.at("external");
  // Every request to a partner names its route; the engine wants a default one.
  external["sip"]["core_uri"] = external["sip"]["debug_core_uri"] = partners_.begin()->second->peer.route;
  setup_side(Side::external, external);
}

//------------------------------------------------------------------------------
// One side's SIP engine, on the address its "advertise" names unless "listen" says otherwise: what one side sends to
// the other side's address does not reach the engine meant for that side.
void Gateway::setup_side(Side side, const Json &cfg) {
  auto &end = sides_[at(side)];
  end.cfg = {{"sip", cfg.at("sip")}, {"tls", cfg.at("tls")}, {"media", cfg.at("media")}};
  auto &sip = end.cfg.at("sip");
  end.host = sip.at("advertise");
  const auto listen = sip.value("listen", "0.0.0.0");
  sip["listen"] = resolve_ipv4(listen == "0.0.0.0" ? end.host : listen);
  auto &media = end.cfg.at("media");
  media["bind"] = resolve_ipv4(media.value("bind", media.at("advertise").get<std::string>()));
  auto config = sip_config(end.cfg, clear_);
  config.service = &service_;
  config.asserts_service = true;
  // Every message names the identity of its partner (headers_for); this is for those the engine sends itself.
  config.asserted_identity = "<" + config.identity + ">";
  SipCallbacks callbacks;
  callbacks.on_request = [this, side](const SipMessage &message) { return incoming(side, message); };
  callbacks.on_call_state = [this, side](std::string_view dialog, SipCallState state, int) {
    call_state(side, std::string(dialog), state);
  };
  callbacks.on_error = [side](std::string_view reason) {
    event("sip_error", {{"side", side == Side::internal ? "internal" : "external"}, {"reason", reason}});
  };
  callbacks.on_subscription_ended = [this, side](std::string_view dialog, int) {
    schedule([this, side, id = std::string(dialog)] {
      if (const auto found = subscriptions_[at(side)].find(id); found != subscriptions_[at(side)].end())
        end_subscription(found->second);
    });
  };
  end.sip = std::make_unique<SipEngine>(std::move(config), std::move(callbacks));
  end.sip->set_body_filters(
      [this, side](const SipTransmission &transmission, std::vector<BodyPart> parts) {
        return protect(side, transmission, std::move(parts), true);
      },
      [this, side](const SipTransmission &transmission, std::vector<BodyPart> parts) {
        return protect(side, transmission, std::move(parts), false);
      });
}

//------------------------------------------------------------------------------
// A partner: {"host", "port", "media_host", "spk" (as a peer's), "service_uri": its gateway's URI, "internal_uri": the
// URI by which this system's server knows the partner (its "service_uri" there), "certificate_name": the DNS name its
// certificate must have (default "host"), "outgoing" and "incoming" (policy_of), "remove": XML element names}.
void Gateway::setup_partner(const std::string &domain, const Json &entry) {
  auto peer = configured_peer(domain, entry, clear_, service_.service == Service::mcvideo);
  peer.domain = domain;
  Names names{server_.service_uri, entry.at("internal_uri"), cfg_.at("gateway").at("service_uri"), peer.service_uri};
  for (const auto &[other, partner] : partners_)
    if (partner->topology.names().partner_inside == names.partner_inside ||
        partner->topology.names().partner_outside == names.partner_outside)
      throw std::runtime_error("the partners " + other + " and " + domain + " have a gateway URI in common");
  if (peer.spk.operator bool() != server_.spk.operator bool())
    throw std::runtime_error("partner " + domain + ": an SPK is needed on both sides of the gateway, or on none");
  partners_[domain] = std::make_unique<Partner>(Partner{
      domain, entry.value("certificate_name", peer.host), peer,
      Topology(names, session_limit, service_.service == Service::mcdata ? ";mcdata-session=" : ";mcptt-session="),
      policy_of(entry, "outgoing"), policy_of(entry, "incoming"), entry.value("remove", std::set<std::string>{})});
}

//------------------------------------------------------------------------------
Partner *Gateway::partner_at(const std::string &address) {
  for (const auto &[domain, partner] : partners_)
    if (address_of(partner->peer.host) == address) return partner.get();
  return nullptr;
}

//------------------------------------------------------------------------------
// Helper: the partner a message on the internal side is of, by the identity asserted in it; nothing without one.
Partner *Gateway::partner_named(const std::vector<SipHeader> &headers) {
  const auto uri = uri_of(get_header(headers, "P-Asserted-Identity"));
  for (const auto &[domain, partner] : partners_)
    if (partner->topology.names().partner_inside == uri) return partner.get();
  return nullptr;
}

//------------------------------------------------------------------------------
// TS 33.180 clause 11.1.3: the IS proxy. Each side's XML bodies are protected under the SPK shared with that side: what
// arrives is verified and decrypted, what leaves is encrypted and signed, whenever that side has an SPK.
std::vector<BodyPart> Gateway::protect(Side side, const SipTransmission &transmission, std::vector<BodyPart> parts,
                                       bool outgoing) {
  if (side == Side::internal) {
    if (!server_.spk_key) return parts;
    if (!outgoing) return unprotect_from_peer(std::move(parts), server_, rules_, protection_);
    // TS 33.180 annex F.1.4: the key derives from the sender's URI, here the one the server knows the partner by.
    const auto *partner = partner_named(transmission.headers);
    if (!partner) {
      if (parts.empty()) return parts;
      throw std::runtime_error("a message to the server without the identity of a partner");
    }
    return protect_for_peer(std::move(parts), server_, partner->topology.names().partner_inside, true, rules_,
                            protection_);
  }
  const auto *partner = partner_at(transmission.address);
  if (!partner || !partner->peer.spk_key) return parts;
  return outgoing ? protect_for_peer(std::move(parts), partner->peer, partner->topology.names().own_outside, true,
                                     rules_, protection_)
                  : unprotect_from_peer(std::move(parts), partner->peer, rules_, protection_);
}

//------------------------------------------------------------------------------
// TS 33.180 clause 6.3.2: whether the message comes from this system's server (internal) or from the partner: its
// address and, over TLS, the name in its certificate, since every partner's certificate may be of the same CA.
bool Gateway::trusted(Side side, const SipMessage &message, const Partner *partner) {
  if (side == Side::internal) return message.source_address == address_of(server_.host);
  if (!partner || address_of(partner->peer.host) != message.source_address) return false;
  if (clear_) return true;
  return std::any_of(message.tls_peer_names.begin(), message.tls_peer_names.end(),
                     [&](const std::string &name) { return same_host(name, partner->certificate_name); });
}

//------------------------------------------------------------------------------
// Helper: a request refused by local policy: TS 24.379 clause 6.8.2 step 2 (exit point) or 6.8.3 step 2 (entry point).
SipResponse Gateway::refuse(Side side, const SipMessage &message, int status, const std::string &reason) {
  SipResponse response;
  response.status_code = status;
  if (status == 403)
    response.headers = {{"Warning", warning_value(sides_[at(side)].host,
                                                  side == Side::internal
                                                      ? "179 service not authorized with the interconnected system"
                                                      : "180 service not authorized by the interconnected system")}};
  ++refused_;
  event("request_refused", {{"side", side == Side::internal ? "internal" : "external"},
                            {"method", message.method},
                            {"status", status},
                            {"reason", reason}});
  return response;
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 6.8.2 and 6.8.3, steps 1 and 2: the partner system a new request is for (from the Request-URI) or
// from (from the P-Asserted-Identity), and whether local policy lets it pass; nothing with the refusal otherwise.
Partner *Gateway::admit(Side side, const SipMessage &message, SipResponse &refusal) {
  if (side == Side::internal) {
    if (!trusted(side, message, nullptr)) {
      refusal = refuse(side, message, 403, "not the server of this system");
      return nullptr;
    }
    for (const auto &[domain, partner] : partners_)
      if (partner->topology.target(side, message.request_uri)) {
        if (partner->outgoing.permits(message, service_)) return partner.get();
        refusal = refuse(side, message, 403, "not allowed to " + domain);
        return nullptr;
      }
    refusal = refuse(side, message, 404, "no partner has the Request-URI");
    return nullptr;
  }
  auto *partner = partner_at(message.source_address);
  if (!trusted(side, message, partner)) {
    refusal = refuse(side, message, 403, "not a partner's gateway");
    return nullptr;
  }
  std::string asserted;
  try {
    asserted = asserted_identity(message);
  } catch (const std::exception &) {
    // no single identity: refused below
  }
  const auto info = service_info(message, service_);
  // TS 24.282 clause 9.2.2.5.1 step 5 e): a partner's non-controlling function sends an SDS on a regroup to the members of
  // its group, named in <associated-group-id>.
  const bool of_constituent = uri_domain(info.associated_group) == partner->domain && !info.associated_group.empty();
  if (const auto reason = partner_request_refusal(partner->peer, asserted, info.calling_user,
                                                  of_constituent ? info.associated_group : info.calling_group,
                                                  regroup_request(message, service_))) {
    refusal = refuse(side, message, 403, *reason);
    return nullptr;
  }
  if (!partner->incoming.permits(message, service_)) {
    refusal = refuse(side, message, 403, "not allowed from " + partner->domain);
    return nullptr;
  }
  if (!partner->topology.target(side, message.request_uri)) {
    refusal = refuse(side, message, 404, "not a URI of this gateway");
    return nullptr;
  }
  return partner;
}

//------------------------------------------------------------------------------
// Helper: the loose route to the server or the partner's gateway on a side (RFC 3261 section 8.1.2).
std::string Gateway::route_for(Side side, const Partner &partner) const {
  return "<" + (side == Side::internal ? server_.route : partner.peer.route) + ";lr>";
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 6.8.2 step 3 a) and 6.8.3 step 3: the header fields of a message for the other side, with that
// side's addresses and the identity by which it knows the sending system.
std::vector<SipHeader> Gateway::headers_for(Side from, Partner &partner, const std::vector<SipHeader> &headers) {
  auto passed = passed_headers(headers);
  for (auto &header : passed) {
    header.value = partner.topology.rewrite(from, header.value);
    if (same_host(header.name, "Warning")) header.value = own_warning(header.value, sides_[at(opposite(from))].host);
  }
  const auto &names = partner.topology.names();
  passed.push_back(
      {"P-Asserted-Identity", "<" + (from == Side::internal ? names.own_outside : names.partner_inside) + ">"});
  return passed;
}

//------------------------------------------------------------------------------
// Helper: the header fields of a request that starts a dialog or a transaction of its own on the other side.
std::vector<SipHeader> Gateway::request_headers_for(Side from, Partner &partner, const std::vector<SipHeader> &headers) {
  auto passed = headers_for(from, partner, headers);
  passed.push_back({"Route", route_for(opposite(from), partner)});
  return passed;
}

//------------------------------------------------------------------------------
// The bodies of a message for the other side but the SDP, which is written anew: the addresses in the XML documents
// replaced, those in the links to files too, and in what leaves this system the elements local policy keeps here removed
// (clause 6.8.4).
std::vector<BodyPart> Gateway::parts_for(Side from, Partner &partner, const std::vector<BodyPart> &parts) {
  std::vector<BodyPart> passed;
  for (auto part : parts) {
    if (part.content_type.starts_with("application/sdp")) continue;
    if (xmlsec::is_xml_mime(part.content_type)) {
      if (from == Side::internal && !partner.removed.empty()) part.body = without_elements(part.body, partner.removed);
      part.body = partner.topology.rewrite(from, part.body);
    } else if (part.content_type == rules_.signalling_mime && !part.body.empty()) {
      part.body = with_file_host(part.body, sides_[at(opposite(from))].host);
    }
    passed.push_back(std::move(part));
  }
  return passed;
}

//------------------------------------------------------------------------------
// A response for the other side: its status, header fields and bodies, and its Contact: the alias of a session identity
// (with "isfocus"), or this gateway's own address with the feature tags of the other side's.
SipResponse Gateway::response_for(Side from, Partner &partner, const SipResponse &response) {
  SipResponse passed;
  passed.status_code = response.status_code;
  passed.reason = response.reason;
  passed.headers = headers_for(from, partner, response.headers);
  auto parts = response.parts;
  if (parts.empty() && !response.body.empty()) parts.push_back({response.content_type, response.body});
  passed.parts = parts_for(from, partner, parts);
  passed.provisional_parts = response.status_code < 200 && !passed.parts.empty();
  const auto contact = std::string(get_header(response.headers, "Contact"));
  if (contact.empty()) return passed;
  const auto uri = uri_of(contact), other = partner.topology.translate(from, uri);
  auto tags = parameters_of(contact);
  if (response.status_code >= 300) {
    // A redirect names where to go: only what the other side can reach.
    if (other != uri) passed.headers.push_back({"Contact", "<" + other + ">" + tags});
    return passed;
  }
  if (other != uri) passed.contact_uri = other;
  if (const auto focus = tags.find(";isfocus"); focus != tags.npos) {
    passed.focus = true;
    tags.erase(focus, std::string_view(";isfocus").size());
  }
  passed.contact_tags = tags;
  return passed;
}

//------------------------------------------------------------------------------
// Helper: the media sockets of every call, which end the wait of the run loop.
std::vector<int> Gateway::media_sockets() const {
  std::vector<int> sockets;
  for (const auto &[dialog, call] : calls_[at(Side::internal)]) {
    for (const auto &end : call->ends)
      for (const auto &socket : end.sockets)
        if (socket) sockets.push_back(socket->fd());
    if (!call->data) continue;
    for (const auto &socket : call->data->tunnel)
      if (socket) sockets.push_back(socket->fd());
    for (const auto &endpoint : call->data->endpoints)
      if (endpoint)
        for (const int socket : endpoint->sockets()) sockets.push_back(socket);
  }
  return sockets;
}

//------------------------------------------------------------------------------
// Helper: the BYEs whose other side does not answer, the subscriptions that lapsed, and the status file.
void Gateway::tick() {
  const auto now = monotonic_ms();
  std::vector<std::string> overdue;
  for (const auto &[transaction, waiting] : waiting_byes_)
    if (waiting.second <= now) overdue.push_back(transaction);
  for (const auto &transaction : overdue) answer_bye(transaction);
  std::vector<SubscriptionPtr> lapsed;
  for (const auto &[dialog, subscription] : subscriptions_[at(Side::internal)])
    if (subscription->deadline && subscription->deadline <= now) lapsed.push_back(subscription);
  for (const auto &subscription : lapsed) end_subscription(subscription);
  if (now < next_status_) return;
  next_status_ = now + status_interval_ms;
  Json domains = Json::array();
  for (const auto &[domain, partner] : partners_) domains.push_back(domain);
  write_status(cfg_, {{"ready", true},
                      {"role", "gateway"},
                      {"service", service_.name},
                      {"sip_transport", clear_ ? "tcp" : "tls"},
                      {"partners", domains},
                      {"calls", calls_[at(Side::internal)].size()},
                      {"calls_total", call_count_},
                      {"subscriptions", subscriptions_[at(Side::internal)].size()},
                      {"requests_passed", passed_},
                      {"requests_refused", refused_},
                      {"media_forwarded", forwarded_},
                      {"media_dropped", dropped_},
                      {"floor_rekeyed", rekeyed_},
                      {"xml_decrypted", protection_.decrypted},
                      {"xml_encrypted", protection_.encrypted},
                      {"xml_verified", protection_.verified},
                      {"xml_signed", protection_.signed_bodies},
                      {"signalling_opened", protection_.opened},
                      {"signalling_sealed", protection_.sealed}});
}

//------------------------------------------------------------------------------
void Gateway::run() {
  for (auto &side : sides_) side.sip->start();
  event("gateway_started", {{"partners", partners_.size()}});
  const auto turn = [this](int wait) {
    // One wait covers the internal side and the media; the external side is read right after it.
    sip(Side::internal).poll(std::chrono::milliseconds(wait), media_sockets());
    sip(Side::external).poll(std::chrono::milliseconds(0));
    pending_.run();
    std::vector<CallPtr> calls;
    for (const auto &[dialog, call] : calls_[at(Side::internal)]) calls.push_back(call);
    for (const auto &call : calls) call->data ? relay_data(*call) : relay(*call);
    tick();
  };
  while (!stopping) {
    turn(5);
    for (const auto &command : control_.read()) {
      if (command == "quit")
        stopping = 1;
      else
        event("control_command_unknown", {{"command", command}});
    }
  }
  std::vector<CallPtr> calls;
  for (const auto &[dialog, call] : calls_[at(Side::internal)]) calls.push_back(call);
  for (const auto &call : calls) end_call(call);
  for (int round = 0; round < 50; ++round) turn(5);
  for (auto &side : sides_) side.sip->stop();
}
} // namespace mcx::gateway
