//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The gateway server of a service, MCPTT, MCVideo or MCData ("gateway.service"): the exit and entry point of this MC
// system towards its partner systems (TS 24.379 clauses 5.5 and 6.8, TS 24.281 clauses 5.5 and 6.9, TS 24.282 clauses 5.5
// and 6.8). A back-to-back user agent with a SIP engine on each side, and a relay of the media: RTP and the floor or
// transmission control, for MCData MSRP and the tunnels of IP connectivity. Neither side sees an address, a host name or
// a dialog identifier of the other. As the IS proxy of TS 33.180 clause 11.1.3 it takes the protection off under the SPK
// of one side and applies that of the other; speech, video and the payloads of MCData are protected end to end and pass
// as they are.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.380 V19.4.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 24.581 V19.2.0
// (Rel-19), TS 24.282 V19.7.0 (Rel-19), TS 24.582 V19.0.0 (Rel-19), TS 33.180 V19.4.0 (Rel-19), RFC 3261, RFC 4975.
#pragma once

#include "topology.hpp"

#include "mcx/ipconn.hpp"
#include "mcx/runtime.hpp"
#include "mcx/sip.hpp"
#include "parts/media_relay.hpp"
#include "parts/peer_protection.hpp"
#include "parts/peers.hpp"
#include "parts/task_queue.hpp"

#include <array>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace mcx::gateway {
//------------------------------------------------------------------------------
// What passes in one direction of an interconnection (TS 24.379 clauses 6.8.2 step 2 and 6.8.3 step 2): everything,
// nothing, or the calls of these session types besides what is no call.
struct DirectionPolicy {
  bool allowed = true;
  std::optional<std::set<std::string>> session_types;

  [[nodiscard]] bool permits(const SipMessage &message, const ServiceProfile &service) const;
};

//------------------------------------------------------------------------------
// One partner system: its gateway as a peer of this one, the name its certificate has, and the local policy.
struct Partner {
  std::string domain, certificate_name;
  ServicePeer peer; // on the external side: its host, route, gateway URI and the SPK shared with it
  Topology topology;
  DirectionPolicy outgoing, incoming;
  std::set<std::string> removed; // TS 24.379 clause 6.8.4: the elements that do not leave this system
};

//------------------------------------------------------------------------------
// The calls at a time, each with ports of its own on each side ("media"), unless "media.calls" says otherwise.
constexpr unsigned default_calls = 200;

//------------------------------------------------------------------------------
// No port of the configured ones is free for a call.
struct NoPorts : std::runtime_error {
  using std::runtime_error::runtime_error;
};

//------------------------------------------------------------------------------
// The SDP offer of a change of a call: what is read of it, or the text in an MCData gateway.
struct Offer {
  std::optional<MediaDescription> media;
  std::string sdp;
};

//------------------------------------------------------------------------------
// The media streams of a call: speech, the media plane control (floor or, in MCVideo, transmission control), and video.
enum Stream : std::size_t { audio, control, video, streams };

//------------------------------------------------------------------------------
// One end of a call: the dialog on its side, the far media and the gateway's own sockets there, that of the video in
// an MCVideo gateway only.
struct CallEnd {
  std::string dialog;
  std::optional<MediaDescription> remote;
  MediaDescription local;
  std::array<std::unique_ptr<UdpSocket>, streams> sockets;
  bool confirmed = false; // its INVITE was answered with a 2xx and acknowledged
  std::deque<SipMessage> held; // the other side's INFO and MESSAGE requests that wait for that
  std::deque<Datagram> early_control; // media plane control received before the other end's SDP answer
};

//------------------------------------------------------------------------------
// The media of an MCData communication, by side: MSRP, the relay's "client" being the internal side, or the tunnel of IP
// connectivity (TS 24.582 clause 13).
struct DataMedia {
  std::string received[2]; // the last SDP of each side
  std::shared_ptr<msrp::Endpoint> endpoints[2];
  std::shared_ptr<MediaRelay> relay;
  MsrpMedia remote[2];
  std::unique_ptr<UdpSocket> tunnel[2];
  ipconn::TunnelMedia tunnel_remote[2];
  std::string tunnel_sdp[2]; // this gateway's end, as the side sees it
  bool answered = false;

  MsrpMedia &own(Side side) const { return side == Side::internal ? relay->client_own : relay->controller_own; }
};

//------------------------------------------------------------------------------
// A call through the gateway.
struct Call {
  Partner *partner = nullptr;
  CallEnd ends[2];
  std::unique_ptr<DataMedia> data; // in an MCData gateway, in place of the media of `ends`
  bool ended = false;
  // RFC 3262: the SDP answer went to the calling side in a reliable provisional response; its PRACK came; the UPDATE
  // of the answering side that waits for it.
  bool early_answer = false, acknowledged = false;
  std::function<void()> pending_update;
  std::string waiting_bye; // the transaction of a BYE passed on, answered when the other side has answered it
  std::vector<BodyPart> bye_parts;
};

//------------------------------------------------------------------------------
// A subscription through the gateway: the subscriber's dialog on one side, the notifier's on the other.
struct Subscription {
  struct Held {
    std::string state;
    std::vector<BodyPart> parts;
    std::vector<SipHeader> headers;
    std::string transaction;
  };

  Partner *partner = nullptr;
  Side subscriber = Side::internal;
  std::string event, dialogs[2];
  bool accepted = false;
  std::deque<Held> held; // the NOTIFYs before the subscription's 2xx
  std::uint64_t deadline = 0;
};

//------------------------------------------------------------------------------
class Gateway {
public:
  Gateway(Json cfg, bool disable_tls);

  // Runs until SIGINT, SIGTERM or the control command "quit"; then every call is released.
  void run();

private:
  struct End {
    Json cfg; // "sip", "tls" and "media" of the side
    std::string host;
    std::unique_ptr<SipEngine> sip;
  };

  using CallPtr = std::shared_ptr<Call>;
  using SubscriptionPtr = std::shared_ptr<Subscription>;

  // The dialogs of the calls and subscriptions, per side.
  std::map<std::string, CallPtr> calls_[2];
  std::map<std::string, SubscriptionPtr> subscriptions_[2];

  Json cfg_;
  const ServiceProfile &service_;
  bool clear_; // the debug option --disable-tls
  End sides_[2];
  ServicePeer server_; // this system's server of the service
  std::map<std::string, std::unique_ptr<Partner>> partners_;
  PeerProtectionRules rules_;
  PeerProtectionCounts protection_;
  Control control_;
  TaskQueue pending_;
  std::map<std::string, std::pair<Side, std::uint64_t>> waiting_byes_;
  std::uint64_t next_status_ = 0;
  std::uint64_t forwarded_ = 0, dropped_ = 0, rekeyed_ = 0, refused_ = 0, passed_ = 0, call_count_ = 0;

  SipEngine &sip(Side side) { return *sides_[at(side)].sip; }
  void schedule(std::function<void()> task) { pending_.push_back(std::move(task)); }

  // gateway.cpp: configuration, admission and protection.
  void setup_side(Side side, const Json &cfg);
  void setup_partner(const std::string &domain, const Json &entry);
  void tick();
  std::vector<int> media_sockets() const;
  Partner *partner_at(const std::string &address);
  Partner *partner_named(const std::vector<SipHeader> &headers);
  std::vector<BodyPart> protect(Side side, const SipTransmission &transmission, std::vector<BodyPart> parts,
                                bool outgoing);
  bool trusted(Side side, const SipMessage &message, const Partner *partner);
  Partner *admit(Side side, const SipMessage &message, SipResponse &refusal);
  SipResponse refuse(Side side, const SipMessage &message, int status, const std::string &reason);

  // gateway.cpp: what is passed from one side to the other.
  std::vector<SipHeader> headers_for(Side from, Partner &partner, const std::vector<SipHeader> &headers);
  std::vector<SipHeader> request_headers_for(Side from, Partner &partner, const std::vector<SipHeader> &headers);
  std::vector<BodyPart> parts_for(Side from, Partner &partner, const std::vector<BodyPart> &parts);
  SipResponse response_for(Side from, Partner &partner, const SipResponse &response);
  std::string route_for(Side side, const Partner &partner) const;

  // requests.cpp: requests and subscriptions.
  SipResponse incoming(Side side, const SipMessage &message);
  SipResponse pass_request(Side side, const SipMessage &message, Partner &partner, const std::string &target);
  SipResponse start_subscription(Side side, const SipMessage &message, Partner &partner, const std::string &target);
  SipResponse subscription_request(Side side, const SipMessage &message, const SubscriptionPtr &subscription);
  void pass_notification(const SubscriptionPtr &subscription, const Subscription::Held &notification);
  void end_subscription(const SubscriptionPtr &subscription);
  void respond(Side side, const std::string &transaction, const SipResponse &response);

  // calls.cpp: the calls and their media.
  CallPtr make_call(Partner &partner);
  SipResponse start_call(Side side, const SipMessage &message, Partner &partner, const std::string &target);
  void answered(const CallPtr &call, Side by, const SipResponse &response);
  bool take_answer(const CallPtr &call, Side by, const SipResponse &response, SipResponse &answer);
  void early_answered(const CallPtr &call, SipResponse &answer);
  SipResponse call_request(Side side, const SipMessage &message, const CallPtr &call);
  SipResponse call_released(Side side, const SipMessage &message, const CallPtr &call);
  SipResponse call_changed(Side side, const SipMessage &message, const CallPtr &call);
  SipResponse change_answered(const CallPtr &call, Side by, const SipResponse &response, const Offer &offer);
  void answer_bye(const std::string &transaction);
  void end_call(const CallPtr &call);
  SipResponse pass_request(Side side, const SipMessage &message, const CallPtr &call);
  void call_state(Side side, const std::string &dialog, SipCallState state);
  bool media_protected_alike(const Partner &partner, const MediaDescription &media) const;
  void relay(Call &call);
  void relay_packet(Call &call, Side from, Stream stream, const Datagram &datagram);

  // data_media.cpp: the media of MCData.
  std::string data_offer(const CallPtr &call, Side from, const std::string &sdp);
  std::string data_answer(const CallPtr &call, Side from, const std::string &sdp);
  std::string data_again(const Call &call, Side from, const std::string &sdp) const;
  MsrpMedia listen_on(const CallPtr &call, Side side, bool secure);
  std::optional<msrp::TlsConfig> msrp_tls(Side side, const MsrpMedia &remote) const;
  MediaRelay::Status data_signalling(Partner &partner, Side from, MediaRelay::Bodies &bodies);
  void relay_data(Call &call);
  void relay_tunnel(Call &call, Side from);
};
} // namespace mcx::gateway
