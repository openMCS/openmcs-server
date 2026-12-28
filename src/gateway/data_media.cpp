//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The gateway server (gateway.hpp): the media of MCData communications. MSRP ends here on each side and goes on by
// MediaRelay: the gateway's own address, certificate and MSRP URI alone are seen, the MCData signalling changes keys, the
// payloads pass as they are, and every SEND request is answered as the other system answers it. The datagrams of IP
// connectivity go through a pair of UDP sockets.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19) clauses 6.8 and 20, TS 24.582 V19.0.0 (Rel-19), TS 33.180 V19.4.0 (Rel-19)
// clause 11.1.3, RFC 4975, RFC 4145.

#include "gateway.hpp"

#include <filesystem>

namespace mcx::gateway {
namespace {
constexpr unsigned forbidden = 403, ok = 200;
// The largest SDS message passed on, unless "media.max_message" says otherwise; a file goes on chunk by chunk.
constexpr std::size_t default_max_message = 16U << 20;
constexpr unsigned datagrams_per_turn = 256;

//------------------------------------------------------------------------------
// Helper: the first of a side's ports ("media.<name>", one per call) that `take` can use; any free port when none are
// configured.
template <typename Take> auto on_free_port(const Json &media, const char *name, Take take) {
  const auto first = media.value(name, 0U), count = first ? media.value("calls", default_calls) : 1U;
  for (unsigned slot = 0; slot < count; ++slot) try {
      return take(static_cast<std::uint16_t>(first ? first + slot : 0));
    } catch (const std::exception &) {
      // Taken by another call: the next one.
    }
  throw NoPorts("no media ports free");
}
} // namespace

//------------------------------------------------------------------------------
// RFC 4975 section 14: the certificate of a side, and the far end's identity: the fingerprint in its SDP.
std::optional<msrp::TlsConfig> Gateway::msrp_tls(Side side, const MsrpMedia &remote) const {
  const auto &tls = sides_[at(side)].cfg.at("tls");
  const auto file = [&tls](const char *field) {
    const auto path = tls.value(field, std::string{});
    return !path.empty() && std::filesystem::is_regular_file(path) ? path : std::string{};
  };
  msrp::TlsConfig config{file("ca_file"), file("cert_file"), file("key_file"), {}, remote.fingerprint};
  if (config.ca_file.empty() || config.cert_file.empty() || config.key_file.empty()) return std::nullopt;
  config.expected_name = remote.path.empty() ? std::string{} : msrp::parse_uri(remote.path).host;
  return config;
}

//------------------------------------------------------------------------------
// The gateway's MSRP end on a side, listening; the far end is not known yet (expect_peer, or connect).
MsrpMedia Gateway::listen_on(const CallPtr &call, Side side, bool secure) {
  const auto &media = sides_[at(side)].cfg.at("media");
  const auto tls = secure ? msrp_tls(side, {}) : std::nullopt;
  if (secure && !tls) throw std::runtime_error("an msrps offer and no TLS certificate");
  MsrpMedia own;
  own.address = resolve_ipv4(media.at("advertise").get<std::string>());
  const auto local = on_free_port(media, "msrp_port", [&](std::uint16_t port) {
    return call->data->endpoints[at(side)]->listen(own.address, call->data->relay->callbacks(side == Side::internal),
                                                   tls ? &*tls : nullptr, port);
  });
  own.port = local.port;
  own.path = local.text();
  own.secure = local.secure;
  if (tls) own.fingerprint = msrp::certificate_fingerprint(tls->cert_file);
  return own;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 6.8 with RFC 3264: the SDP offer of one side as the other gets it. Throws when it cannot be used.
std::string Gateway::data_offer(const CallPtr &call, Side from, const std::string &sdp) {
  auto &data = *call->data;
  const auto to = opposite(from);
  data.received[at(from)] = sdp;
  if (sdp.find("udp MCDATA") != sdp.npos) {
    data.tunnel_remote[at(from)] = ipconn::parse_tunnel_sdp(sdp);
    for (const auto side : {Side::internal, Side::external}) {
      const auto &media = sides_[at(side)].cfg.at("media");
      const auto bind = media.at("bind").get<std::string>();
      data.tunnel[at(side)] = on_free_port(
          media, "tunnel_port", [&](std::uint16_t port) { return std::make_unique<UdpSocket>(bind, port); });
      const auto port = data.tunnel[at(side)]->port();
      data.tunnel_sdp[at(side)] =
          ipconn::tunnel_sdp({resolve_ipv4(media.at("advertise").get<std::string>()), port, port}, 1);
    }
    return data.tunnel_sdp[at(to)];
  }
  const auto offer = parse_msrp_sdp(sdp);
  (void)msrp::parse_uri(offer.path);
  if (offer.setup == "passive") throw std::runtime_error("an MSRP offer that only listens");
  data.remote[at(from)] = offer;
  for (auto &endpoint : data.endpoints) endpoint = std::make_shared<msrp::Endpoint>();
  MediaRelay::Hooks hooks;
  hooks.between_systems = true;
  hooks.max_message = cfg_.at("media").value("max_message", default_max_message);
  hooks.pass = [this, partner = call->partner](bool internal, MediaRelay::Bodies &bodies) {
    return data_signalling(*partner, internal ? Side::internal : Side::external, bodies);
  };
  hooks.report = [this, partner = call->partner](const char *what, bool internal, unsigned status,
                                                 const std::string &detail) {
    if (std::string_view(what) == "sent") {
      ++forwarded_;
      return;
    }
    event(std::string("media_") + what, {{"partner", partner->domain},
                                         {"side", internal ? "internal" : "external"},
                                         {"status", status},
                                         {"detail", detail}});
  };
  data.relay = std::make_shared<MediaRelay>(data.endpoints[at(Side::internal)], data.endpoints[at(Side::external)],
                                            std::move(hooks));
  data.own(to) = listen_on(call, to, offer.secure);
  data.own(to).setup = "actpass";
  return relay_sdp(sdp, data.own(to), true);
}

//------------------------------------------------------------------------------
// The SDP answer likewise, and the connections with both sides (RFC 4145, RFC 6135): the gateway connects to a side that
// answered "passive" and listens for one that answered "active"; towards the side of the offer it has the role the answer
// has. Throws when the answer cannot be used.
std::string Gateway::data_answer(const CallPtr &call, Side from, const std::string &sdp) {
  auto &data = *call->data;
  const auto to = opposite(from);
  data.received[at(from)] = sdp;
  if (data.tunnel[at(from)]) {
    data.tunnel_remote[at(from)] = ipconn::parse_tunnel_sdp(sdp);
    data.answered = true;
    return data.tunnel_sdp[at(to)];
  }
  if (data.answered) return relay_sdp(sdp, data.own(to), true); // again, after a reliable 183
  const auto &answer = data.remote[at(from)] = parse_msrp_sdp(sdp), &offer = data.remote[at(to)];
  const auto connect = [this](const CallPtr &held, Side side) {
    auto &end = *held->data->endpoints[at(side)];
    const auto &remote = held->data->remote[at(side)];
    const auto tls = remote.secure ? msrp_tls(side, remote) : std::nullopt;
    end.connect(msrp::parse_uri(remote.path), end.local(), held->data->relay->callbacks(side == Side::internal),
                tls ? &*tls : nullptr);
  };
  if (answer.setup == "active")
    data.endpoints[at(from)]->expect_peer(msrp::parse_uri(answer.path), answer.fingerprint);
  else
    connect(call, from);
  data.own(from).setup = answer.setup == "active" ? "passive" : "active";

  data.own(to) = listen_on(call, to, offer.secure);
  // RFC 6544 section 4.5: port 9 cannot be connected to.
  const bool reachable = offer.setup == "actpass" && offer.port != 0 && offer.port != 9;
  data.own(to).setup = answer.setup == "active" && reachable ? "active" : "passive";
  if (data.own(to).setup == "passive") {
    data.endpoints[at(to)]->expect_peer(msrp::parse_uri(offer.path), offer.fingerprint);
  } else {
    // After the answer has gone, by which the other side knows this gateway's MSRP URI.
    schedule([this, connect, to, weak = std::weak_ptr(call)] {
      const auto held = weak.lock();
      if (!held || held->ended) return;
      try {
        connect(held, to);
      } catch (const std::exception &error) {
        event("media_failed", {{"partner", held->partner->domain}, {"detail", error.what()}});
      }
    });
  }
  data.answered = true;
  return relay_sdp(sdp, data.own(to), true);
}

//------------------------------------------------------------------------------
// The SDP of a later offer or answer: the connections stay.
std::string Gateway::data_again(const Call &call, Side from, const std::string &sdp) const {
  const auto to = opposite(from);
  return call.data->tunnel[at(to)] ? call.data->tunnel_sdp[at(to)] : relay_sdp(sdp, call.data->own(to), true);
}

//------------------------------------------------------------------------------
// TS 33.180 clause 11.1.3 for the MCData signalling in an SDS message over MSRP, as Gateway::protect for SIP: opened under
// the SPK of the side it comes from, sealed under that of the other; the data payloads stay as they are.
MediaRelay::Status Gateway::data_signalling(Partner &partner, Side from, MediaRelay::Bodies &bodies) {
  const auto to = opposite(from);
  const auto peer_at = [&](Side side) -> const ServicePeer & { return side == Side::internal ? server_ : partner.peer; };
  const auto &names = partner.topology.names();
  std::vector<BodyPart> parts;
  for (const auto &[type, body] : bodies) parts.push_back({type, body});
  try {
    if (peer_at(from).spk_key) parts = unprotect_from_peer(std::move(parts), peer_at(from), rules_, protection_);
    parts = parts_for(from, partner, parts);
    if (peer_at(to).spk_key)
      parts = protect_for_peer(std::move(parts), peer_at(to),
                               to == Side::internal ? names.partner_inside : names.own_outside, true, rules_, protection_);
  } catch (const std::exception &error) {
    ++dropped_;
    event("media_refused", {{"partner", partner.domain}, {"reason", error.what()}});
    return {forbidden, "Forbidden"};
  }
  bodies.clear();
  for (auto &part : parts) bodies[part.content_type] = std::move(part.body);
  return {ok, "OK"};
}

//------------------------------------------------------------------------------
void Gateway::relay_data(Call &call) {
  if (call.data->relay) call.data->relay->tick(monotonic_ms());
  if (call.data->answered && call.data->tunnel[0])
    for (const auto side : {Side::internal, Side::external}) relay_tunnel(call, side);
}

//------------------------------------------------------------------------------
// TS 24.582 clauses 13.2 and 13.3: the datagrams of a tunnel, only GRE-in-UDP from the address and port of the SDP.
void Gateway::relay_tunnel(Call &call, Side from) {
  auto &data = *call.data;
  const auto &source = data.tunnel_remote[at(from)], &target = data.tunnel_remote[at(opposite(from))];
  for (unsigned count = 0; count < datagrams_per_turn; ++count) {
    const auto datagram = data.tunnel[at(from)]->receive();
    if (!datagram) return;
    try {
      if (!UdpSocket::matches(datagram->source, source.address, source.source_port.value_or(source.port)))
        throw std::runtime_error("not from the other end of the tunnel");
      (void)ipconn::decapsulate(datagram->bytes);
      data.tunnel[at(opposite(from))]->send(datagram->bytes, target.address, target.port);
      ++forwarded_;
    } catch (const std::exception &) {
      ++dropped_;
    }
  }
}
} // namespace mcx::gateway
