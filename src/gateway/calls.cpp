//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The gateway server (gateway.hpp): the calls, their changes and release, and the relay of their media (that of MCData:
// data_media.cpp).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clause 6.8, TS 24.380 V19.4.0 (Rel-19), TS 33.180 V19.4.0 (Rel-19) clauses
// 9.4 and 11.1.3, RFC 3261, RFC 3262, RFC 3264, RFC 3311.

#include "gateway.hpp"

#include <algorithm>

namespace mcx::gateway {
namespace {
// How long a BYE waits for the other side's answer before it is answered all the same, before its sender gives up
// (RFC 3261 section 17.1.2.2, 64*T1).
constexpr std::uint64_t bye_wait_ms = 5000;
constexpr std::size_t early_control_limit = 8;
constexpr std::size_t held_requests_limit = 8;

//------------------------------------------------------------------------------
// Helper: the SDP of a response, if it has one that can be read.
std::optional<MediaDescription> sdp_of(const SipResponse &response) {
  for (const auto &part : response.parts)
    if (part.content_type.starts_with("application/sdp")) try {
        return parse_sdp(part.body);
      } catch (const std::exception &) {
        return std::nullopt;
      }
  return std::nullopt;
}

//------------------------------------------------------------------------------
// Helper: the SDP among the bodies of a request or response, as text; empty without one.
template <typename Message> std::string sdp_text(const Message &message) {
  for (const auto &part : message.parts)
    if (part.content_type.starts_with("application/sdp")) return part.body;
  return message.content_type.starts_with("application/sdp") ? message.body : std::string{};
}

//------------------------------------------------------------------------------
// Helper: an SDP without its origin, whose version may differ in a session refresh (RFC 4028 section 7.4).
std::string without_origin(const std::string &sdp) {
  const auto start = sdp.find("\no=");
  return start == sdp.npos ? sdp : sdp.substr(0, start) + sdp.substr(sdp.find('\n', start + 1));
}

//------------------------------------------------------------------------------
// Helper: the far side's media with this gateway's address and ports in place of its own (RFC 3264).
MediaDescription mirror(MediaDescription media, const MediaDescription &local) {
  media.address = media.floor_address = local.address;
  media.audio_port = local.audio_port;
  media.rtcp_port = local.rtcp_port;
  media.floor_port = local.floor_port;
  if (media.video && local.video) {
    media.video->port = local.video->port;
    media.video->rtcp_port = local.video->rtcp_port;
  }
  return media;
}

//------------------------------------------------------------------------------
// Helper: whether a provisional response is a reliable one (RFC 3262).
bool reliable(const SipResponse &response) {
  return get_header(response.headers, "Require").find("100rel") != std::string_view::npos;
}
} // namespace

//------------------------------------------------------------------------------
// Helper: a call with its sockets on both sides, on the first ports free there: a pair for RTP and one for the media plane
// control, in MCVideo another pair for the video. Those of MCData come with its offer (data_offer).
Gateway::CallPtr Gateway::make_call(Partner &partner) {
  auto call = std::make_shared<Call>();
  call->partner = &partner;
  if (service_.service == Service::mcdata) {
    call->data = std::make_unique<DataMedia>();
    const auto limit = cfg_.at("media").value("calls", default_calls);
    return calls_[at(Side::internal)].size() < limit ? call : nullptr;
  }
  for (const auto side : {Side::internal, Side::external}) {
    const auto &cfg = sides_[at(side)].cfg;
    const auto &media = cfg.at("media");
    std::set<unsigned> used;
    for (const auto &[dialog, other] : calls_[at(side)]) used.insert(other->ends[at(side)].local.audio_port);
    auto &end = call->ends[at(side)];
    const auto bind = media.at("bind").get<std::string>();
    for (unsigned slot = 0; slot < media.value("calls", default_calls) && !end.sockets[audio]; ++slot) {
      end.local = local_media(cfg, 2 * slot);
      if (used.contains(end.local.audio_port)) continue;
      try {
        end.sockets[control] = std::make_unique<UdpSocket>(bind, end.local.floor_port);
        if (service_.service == Service::mcvideo) {
          auto &own = end.local.video.emplace();
          own.port = static_cast<std::uint16_t>(media.at("video_port").get<unsigned>() + 2 * slot);
          own.rtcp_port = static_cast<std::uint16_t>(own.port + 1);
          end.sockets[video] = std::make_unique<UdpSocket>(bind, own.port);
        }
        end.sockets[audio] = std::make_unique<UdpSocket>(bind, end.local.audio_port);
      } catch (const std::exception &) {
        end.sockets = {}; // a port another program holds: the next slot
      }
    }
    if (!end.sockets[audio]) return nullptr;
  }
  return call;
}

//------------------------------------------------------------------------------
// TS 33.180 clause 11.1.3: the floor or transmission control of a protected call changes keys here, so both sides
// need an SPK.
bool Gateway::media_protected_alike(const Partner &partner, const MediaDescription &media) const {
  return !media.protected_media || (server_.spk && partner.peer.spk);
}

//------------------------------------------------------------------------------
// An initial INVITE: one towards the other side, with the gateway's media there; the answer follows (answered).
SipResponse Gateway::start_call(Side side, const SipMessage &message, Partner &partner, const std::string &target) {
  const auto sdp = sdp_text(message);
  if (service_.service == Service::mcdata ? sdp.empty() : !message.remote_media)
    return refuse(side, message, 488, "no SDP offer");
  if (message.remote_media && !media_protected_alike(partner, *message.remote_media))
    return refuse(side, message, 488, "protected media without an SPK");
  const auto busy = [&] {
    // RFC 3261 section 21.5.4: for now.
    auto response = refuse(side, message, 503, "no media ports free");
    response.headers.push_back({"Retry-After", "5"});
    return response;
  };
  const auto call = make_call(partner);
  if (!call) return busy();
  std::string offer;
  if (call->data) try {
      offer = data_offer(call, side, sdp);
    } catch (const NoPorts &) {
      return busy();
    } catch (const std::exception &error) {
      return refuse(side, message, 488, error.what());
    }
  const auto other = opposite(side);
  auto &from = call->ends[at(side)], &to = call->ends[at(other)];
  from.dialog = message.dialog_id;
  from.remote = message.remote_media;
  auto headers = request_headers_for(side, partner, message.headers);
  // A session identity (TS 24.379 clause 6.3.3.1.2, a controlling function's) goes as its alias, another Contact as
  // this gateway's address; each with the feature tags of the caller's.
  if (const auto contact = std::string(get_header(message.headers, "Contact")); !contact.empty()) {
    const auto uri = uri_of(contact), alias = partner.topology.translate(side, uri), tags = parameters_of(contact);
    if (alias != uri)
      headers.push_back({"Contact", "<" + alias + ">" + tags});
    else if (!tags.empty())
      headers.push_back({"Contact", tags});
  }
  const auto parts = parts_for(side, partner, message.parts);
  const auto on_answer = [this, other, weak = std::weak_ptr(call)](const SipResponse &answer) {
    schedule([this, other, weak, answer] {
      if (const auto held = weak.lock()) answered(held, other, answer);
    });
  };
  to.dialog = call->data ? sip(other).invite_sdp(target, offer, parts, on_answer, headers)
                         : sip(other).invite(target, mirror(*from.remote, to.local), parts, on_answer, headers);
  for (const auto one : {Side::internal, Side::external}) calls_[at(one)][call->ends[at(one)].dialog] = call;
  // The BYE of either side is answered once the other side has answered it (call_released).
  sip(other).answer_bye_later(to.dialog);
  schedule([this, side, dialog = from.dialog] { sip(side).answer_bye_later(dialog); });
  ++call_count_;
  ++passed_;
  event("call_passed",
        {{"partner", partner.domain}, {"direction", side == Side::internal ? "outgoing" : "incoming"}});
  SipResponse response;
  response.status_code = 100;
  response.reason = "Trying";
  response.deferred = true;
  response.peer_route = route_for(side, partner);
  return response;
}

//------------------------------------------------------------------------------
// The SDP answer of the called side in a response, or the one of its reliable provisional response before (RFC 3262
// section 5: not sent again), with this gateway's media in the answer that goes on; false when there is none to use.
bool Gateway::take_answer(const CallPtr &call, Side by, const SipResponse &response, SipResponse &answer) {
  auto &far = call->ends[at(by)];
  if (call->data) {
    auto sdp = sdp_text(response);
    if (sdp.empty() && call->early_answer) sdp = call->data->received[at(by)];
    if (sdp.empty()) return false;
    try {
      answer.local_sdp = data_answer(call, by, sdp);
      return true;
    } catch (const std::exception &error) {
      event("media_refused", {{"partner", call->partner->domain}, {"reason", error.what()}});
      return false;
    }
  }
  if (const auto media = sdp_of(response)) {
    if (!media_protected_alike(*call->partner, *media)) return false;
    far.remote = media;
  } else if (!call->early_answer || !far.remote) {
    return false;
  }
  answer.local_media = mirror(*far.remote, call->ends[at(opposite(by))].local);
  return true;
}

//------------------------------------------------------------------------------
// RFC 3262: the SDP answer in a reliable provisional response goes on reliably; the UPDATE that follows it (TS 24.379
// clause 6.3.3.1.8) waits for its PRACK (call_changed).
void Gateway::early_answered(const CallPtr &call, SipResponse &answer) {
  answer.reliable = true;
  call->early_answer = true;
  call->acknowledged = false;
  answer.on_prack = [weak = std::weak_ptr(call)](bool acknowledged) {
    const auto held = weak.lock();
    if (!held || !acknowledged) return;
    held->acknowledged = true;
    if (const auto update = std::exchange(held->pending_update, {})) update();
  };
}

//------------------------------------------------------------------------------
// A response to the INVITE of a call, from the called side.
void Gateway::answered(const CallPtr &call, Side by, const SipResponse &response) {
  if (call->ended || response.status_code <= 100) return;
  const auto to = opposite(by);
  const auto &near = call->ends[at(to)];
  auto answer = response_for(by, *call->partner, response);
  if (response.status_code < 200) {
    if (reliable(response) && !call->early_answer && take_answer(call, by, response, answer))
      early_answered(call, answer);
  } else if (response.status_code < 300 && !take_answer(call, by, response, answer)) {
    event("call_answer_rejected", {{"partner", call->partner->domain}});
    answer = {};
    answer.status_code = 500;
  }
  try {
    sip(to).answer(near.dialog, answer);
  } catch (const std::exception &error) {
    event("call_answer_failed", {{"reason", error.what()}});
    if (answer.status_code >= 200) return end_call(call);
  }
  if (answer.status_code >= 300) end_call(call);
}

//------------------------------------------------------------------------------
// A request within a call.
SipResponse Gateway::call_request(Side side, const SipMessage &message, const CallPtr &call) {
  SipResponse response;
  if (message.method == "BYE") return call_released(side, message, call);
  if (message.method == "INVITE" || message.method == "UPDATE") return call_changed(side, message, call);
  if (message.method != "INFO" && message.method != "MESSAGE") {
    response.status_code = 405;
    return response;
  }
  // One side may be confirmed, and send at once (the SIP INFO request with the current speaker, TS 24.379 clause
  // 10.1.1.5.2.3), before the other has acknowledged its 2xx.
  if (auto &far = call->ends[at(opposite(side))]; !far.confirmed) {
    if (message.transaction_id.empty() || far.held.size() >= held_requests_limit) {
      response.status_code = 480;
      return response;
    }
    far.held.push_back(message);
    response.deferred = true;
    return response;
  }
  return pass_request(side, message, call);
}

//------------------------------------------------------------------------------
// An INFO or MESSAGE request goes on in the other side's dialog, whose answer comes back.
SipResponse Gateway::pass_request(Side side, const SipMessage &message, const CallPtr &call) {
  SipResponse response;
  const auto other = opposite(side);
  const auto parts = parts_for(side, *call->partner, message.parts);
  std::string type, body;
  if (!parts.empty()) std::tie(type, body) = message_body(parts, "mcx-gateway-part");
  try {
    sip(other).request_in_dialog(call->ends[at(other)].dialog, message.method, type, body,
                                 headers_for(side, *call->partner, message.headers),
                                 [this, side, other, call, id = message.transaction_id](const SipResponse &answer) {
                                   if (answer.status_code >= 200)
                                     respond(side, id, response_for(other, *call->partner, answer));
                                 });
    response.deferred = true;
  } catch (const std::exception &) {
    response.status_code = 481;
  }
  return response;
}

//------------------------------------------------------------------------------
// A BYE goes on with its body (a <release-reason>) and is answered when the other side has answered it.
SipResponse Gateway::call_released(Side side, const SipMessage &message, const CallPtr &call) {
  SipResponse response;
  response.status_code = 200;
  const auto other = opposite(side);
  const auto &dialog = call->ends[at(other)].dialog;
  // Crossing BYEs: the one that waits is answered by this one.
  if (const auto waiting = std::exchange(call->waiting_bye, {}); !waiting.empty())
    schedule([this, waiting] { answer_bye(waiting); });
  if (message.transaction_id.empty() || !sip(other).dialog_active(dialog)) return response;
  call->waiting_bye = message.transaction_id;
  waiting_byes_[message.transaction_id] = {side, monotonic_ms() + bye_wait_ms};
  try {
    sip(other).bye(
        dialog,
        [this, id = message.transaction_id](const SipResponse &answer) {
          if (answer.status_code >= 200) schedule([this, id] { answer_bye(id); });
        },
        headers_for(side, *call->partner, message.headers), parts_for(side, *call->partner, message.parts));
    response.deferred = true;
  } catch (const std::exception &error) {
    event("call_release_failed", {{"reason", error.what()}});
    waiting_byes_.erase(message.transaction_id);
    call->waiting_bye.clear();
  }
  return response;
}

//------------------------------------------------------------------------------
void Gateway::answer_bye(const std::string &transaction) {
  const auto found = waiting_byes_.find(transaction);
  if (found == waiting_byes_.end()) return;
  const auto side = found->second.first;
  waiting_byes_.erase(found);
  SipResponse ok;
  ok.status_code = 200;
  ok.reason = "OK";
  sip(side).respond(transaction, ok);
}

//------------------------------------------------------------------------------
// A re-INVITE or an UPDATE. A session refresh (RFC 4028) is answered on its own side; a change goes to the other side,
// whose answer comes back.
SipResponse Gateway::call_changed(Side side, const SipMessage &message, const CallPtr &call) {
  SipResponse response;
  const auto other = opposite(side);
  auto &own = call->ends[at(side)], &far = call->ends[at(other)];
  const Offer offer{message.remote_media, sdp_text(message)};
  if (call->data ? offer.sdp.empty() || !call->data->answered
                 : !offer.media || !far.remote || !own.remote || !media_protected_alike(*call->partner, *offer.media)) {
    response.status_code = 488;
    return response;
  }
  const auto parts = parts_for(side, *call->partner, message.parts);
  const bool invite = message.method == "INVITE";
  if (call->data && invite && parts.empty() &&
      without_origin(offer.sdp) == without_origin(call->data->received[at(side)])) {
    response.status_code = 200;
    response.local_sdp = data_again(*call, other, call->data->received[at(other)]);
    return response;
  }
  if (!call->data && invite && parts.empty() && own.remote->floor_ssrc == offer.media->floor_ssrc &&
      own.remote->direction == offer.media->direction &&
      (own.remote->video ? own.remote->video->direction : "") ==
          (offer.media->video ? offer.media->video->direction : "")) {
    own.remote = offer.media;
    response.status_code = 200;
    response.local_media = mirror(*far.remote, own.local);
    return response;
  }
  const auto headers = headers_for(side, *call->partner, message.headers);
  const auto final_answer = [this, side, other, weak = std::weak_ptr(call), id = message.transaction_id,
                             offer](const SipResponse &answer) {
    schedule([this, side, other, weak, id, offer, answer] {
      sip(side).respond(id, change_answered(weak.lock(), other, answer, offer));
    });
  };
  response.deferred = true;
  if (!invite) {
    auto send = [this, side, other, weak = std::weak_ptr(call), offer, headers, final_answer] {
      const auto held = weak.lock();
      if (!held || held->ended) return;
      try {
        const auto &to = held->ends[at(other)];
        const auto on_answer = [final_answer](const SipResponse &answer) {
          if (answer.status_code >= 200) final_answer(answer);
        };
        if (held->data)
          sip(other).update_sdp(to.dialog, data_again(*held, side, offer.sdp), on_answer, headers);
        else
          sip(other).update(to.dialog, mirror(*offer.media, to.local), on_answer, headers);
      } catch (const std::exception &) {
        SipResponse pending;
        pending.status_code = 491;
        final_answer(pending);
      }
    };
    if (call->early_answer && !call->acknowledged)
      call->pending_update = std::move(send);
    else
      send();
    return response;
  }
  call->early_answer = false;
  const auto on_answer = [this, side, other, weak = std::weak_ptr(call), id = message.transaction_id,
                          final_answer](const SipResponse &answer) {
    if (answer.status_code >= 200) return final_answer(answer);
    if (answer.status_code <= 100 || !reliable(answer)) return;
    schedule([this, side, other, weak, id, answer] {
      const auto held = weak.lock();
      if (!held || held->ended || held->early_answer) return;
      auto progress = response_for(other, *held->partner, answer);
      if (!take_answer(held, other, answer, progress)) return;
      early_answered(held, progress);
      sip(side).respond(id, progress);
    });
  };
  try {
    if (call->data)
      sip(other).reinvite_sdp(far.dialog, data_again(*call, side, offer.sdp), parts, on_answer, headers);
    else
      sip(other).reinvite(far.dialog, mirror(*offer.media, far.local), parts, on_answer, headers);
  } catch (const std::exception &) {
    response = {};
    response.status_code = 491; // RFC 3261 section 14.1: another change is under way
  }
  return response;
}

//------------------------------------------------------------------------------
// The answer to a change passed on: a refusal leaves the session as it was (RFC 3261 section 14.2).
SipResponse Gateway::change_answered(const CallPtr &call, Side by, const SipResponse &response, const Offer &offer) {
  SipResponse failure;
  if (!call || call->ended) {
    failure.status_code = 481;
    return failure;
  }
  const auto to = opposite(by);
  auto answer = response_for(by, *call->partner, response);
  if (response.status_code >= 300) {
    // The engine sends the one body of a refused offer.
    if (!answer.parts.empty()) std::tie(answer.content_type, answer.body) = message_body(answer.parts, "mcx-gateway-part");
    return answer;
  }
  if (!take_answer(call, by, response, answer)) {
    failure.status_code = 500;
    return failure;
  }
  if (call->data)
    call->data->received[at(to)] = offer.sdp;
  else
    call->ends[at(to)].remote = offer.media;
  return answer;
}

//------------------------------------------------------------------------------
// A dialog of a call was confirmed: the requests that waited for it go on. Or it ended. A refused INVITE disconnects before its final response is handled: the call ends a round
// later, so that the response is passed on first.
void Gateway::call_state(Side side, const std::string &dialog, SipCallState state) {
  if (state != SipCallState::disconnected && state != SipCallState::confirmed) return;
  const auto found = calls_[at(side)].find(dialog);
  if (found == calls_[at(side)].end()) return;
  if (state == SipCallState::confirmed) {
    found->second->ends[at(side)].confirmed = true;
    schedule([this, side, call = found->second] {
      if (call->ended) return;
      for (const auto &message : std::exchange(call->ends[at(side)].held, {}))
        if (const auto response = pass_request(opposite(side), message, call); !response.deferred)
          respond(opposite(side), message.transaction_id, response);
    });
    return;
  }
  schedule([this, call = found->second] { schedule([this, call] { end_call(call); }); });
}

//------------------------------------------------------------------------------
// Both dialogs released (a CANCEL for an INVITE without an answer), and the ports free.
void Gateway::end_call(const CallPtr &call) {
  if (call->ended) return;
  call->ended = true;
  for (const auto side : {Side::internal, Side::external}) {
    auto &end = call->ends[at(side)];
    calls_[at(side)].erase(end.dialog);
    for (const auto &message : std::exchange(end.held, {})) {
      SipResponse gone;
      gone.status_code = 481;
      respond(opposite(side), message.transaction_id, gone);
    }
    if (sip(side).dialog_active(end.dialog)) try {
        sip(side).bye(end.dialog);
      } catch (const std::exception &error) {
        event("call_release_failed", {{"reason", error.what()}});
      }
    end.sockets = {};
  }
  if (call->data) {
    if (call->data->relay) call->data->relay->close();
    for (auto &socket : call->data->tunnel) socket.reset();
  }
  event("call_ended", {{"partner", call->partner->domain}});
}

//------------------------------------------------------------------------------
// The packets waiting on a call's sockets.
void Gateway::relay(Call &call) {
  for (const auto side : {Side::internal, Side::external}) {
    auto &end = call.ends[at(side)];
    const bool ready = call.ends[0].remote && call.ends[1].remote;
    // Media plane control that arrived before the SDP answer goes first.
    while (ready && !call.ended && !end.early_control.empty()) {
      const auto datagram = std::move(end.early_control.front());
      end.early_control.pop_front();
      relay_packet(call, side, control, datagram);
    }
    for (const auto stream : {audio, control, video})
      for (int count = 0; count < 32 && !call.ended && end.sockets[stream]; ++count) {
        auto datagram = end.sockets[stream]->receive();
        if (!datagram) break;
        if (ready)
          relay_packet(call, side, stream, *datagram);
        else if (stream == control && end.early_control.size() < early_control_limit)
          end.early_control.push_back(std::move(*datagram));
        else
          ++dropped_;
      }
  }
}

//------------------------------------------------------------------------------
// One packet to the other side, only from the media address of the SDP. TS 33.180 clause 11.1.3: floor or transmission
// control of a protected call is taken off the SPK of one side and put under that of the other; speech and video pass
// as they are.
void Gateway::relay_packet(Call &call, Side from, Stream stream, const Datagram &datagram) {
  const auto to = opposite(from);
  const auto end_of = [stream](const MediaDescription &media) -> std::pair<const std::string &, std::uint16_t> {
    if (stream == control) return {media.floor_address, media.floor_port};
    if (stream == video) return {media.address, media.video ? media.video->port : std::uint16_t{0}};
    return {media.address, media.audio_port};
  };
  const auto &source = *call.ends[at(from)].remote;
  const auto [address, port] = end_of(source);
  const auto [target, target_port] = end_of(*call.ends[at(to)].remote);
  if (!port || !target_port || !UdpSocket::matches(datagram.source, address, port)) {
    ++dropped_;
    return;
  }
  const auto key = [&](Side side) { return side == Side::internal ? server_.spk.get() : call.partner->peer.spk.get(); };
  try {
    auto &socket = *call.ends[at(to)].sockets[stream];
    if (stream == control && source.protected_media) {
      socket.send(key(to)->protect_floor(key(from)->unprotect_floor(datagram.bytes)), target, target_port);
      ++rekeyed_;
    } else {
      socket.send(datagram.bytes, target, target_port);
    }
    ++forwarded_;
  } catch (const std::exception &error) {
    ++dropped_;
    event("media_refused", {{"partner", call.partner->domain}, {"reason", error.what()}});
  }
}
} // namespace mcx::gateway
