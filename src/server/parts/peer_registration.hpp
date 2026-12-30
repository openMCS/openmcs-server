//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Peer registration: a participating function reports the group affiliations of its served users to the servers
// owning the groups, one PUBLISH per user and group, and a controlling function takes them, learning the users served
// by its peers (TS 24.379 clauses 9.2.2.2.6 and 9.2.2.3.3, TS 24.281 clauses 8.2.2.2.6 and 8.2.2.3.3, over MCPTT-3 of
// TS 23.379 clause 7.5.2.4; TS 24.282 clauses 8.3.2.6 and 8.3.3.3 for MCData); and a peer's subscriptions to the
// affiliation status of its users in a group (TS 24.379 clauses 9.2.2.3.4 and 9.2.2.3.5, TS 24.281 clauses 8.2.2.3.4
// and 8.2.2.3.5, TS 24.282 clauses 8.3.3.4 and 8.3.3.5), as an interworking function has them (TS 29.379 clause
// 9.2.1.2.7).
// Used by the MCPTT and MCVideo servers (McServer) and the MCData server (DataServer); the server is its
// PeerRegistrationHost, called per request.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19), TS 24.281 V19.6.0 (Rel-19), TS 24.282 V19.7.0 (Rel-19), TS 23.379
// V19.11.0 (Rel-19), RFC 3903.
#pragma once

#include "mcx/protocol.hpp"
#include "mcx/runtime.hpp"
#include "mcx/service.hpp"
#include "mcx/sip.hpp"
#include "parts/peers.hpp"
#include "parts/service_host.hpp"

#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <set>
#include <string>

namespace mcx {
//------------------------------------------------------------------------------
// A user as peer registration sees it: its MC service ID, client ID, serving peer (empty for a user served here), the
// end of its service authorization and its affiliated groups. TS 24.379 clause 9.2.2.2.6 (TS 24.281 clause 8.2.2.2.6,
// TS 24.282 clause 8.3.2.6) makes the PUBLISH depend on the (de-)affiliation alone, not on any affiliation status
// subscription of the user.
struct PeerUser {
  std::string id, client, peer;
  std::int64_t expires = 0;
  std::set<std::string> groups;
};

//------------------------------------------------------------------------------
// The outcome of TS 24.379 clause 9.2.2.3.3 steps 4 and 5; unavailable: the group document could not be read just now.
enum class GroupAdmission { allowed, refused, unavailable };

//------------------------------------------------------------------------------
// What peer registration needs from its server besides ServiceHost, called per request.
class PeerRegistrationHost : public virtual ServiceHost {
public:
  // The configured peers.
  [[nodiscard]] virtual const PeerMap &peer_table() const = 0;
  // The peer controlling a group's calls or communications, empty for this server.
  virtual std::string registration_group_controller(const std::string &group) = 0;
  // How often the affiliations are published again (<service>.registration_refresh_ms; 0: never).
  [[nodiscard]] virtual std::uint64_t registration_refresh_ms() const = 0;
  // Every user the server knows.
  virtual void each_registration_user(const std::function<void(const PeerUser &)> &visit) = 0;
  // TS 24.379 clause 9.2.2.2.6, last paragraph: the server owning the group refused the (de-)affiliation of a user
  // served here (a final response above 299).
  virtual void registration_refused(const std::string &id, const std::string &group, bool deaffiliation) = 0;
  // Whether the group is known to be over (an MCData regroup of a partner): the refusal of a de-affiliation from it
  // leaves nobody affiliated.
  [[nodiscard]] virtual bool registration_group_ended(const std::string &) const { return false; }
  // TS 24.379 clause 9.2.2.2.7 (TS 24.281 clause 8.2.2.2.7): the server owning the group accepted (2xx) a served user's
  // affiliation (affiliate) or de-affiliation to it: the user's group information entry takes the outcome
  // (TS 24.282 clause 8.3.2.7 likewise).
  virtual void registration_confirmed(const std::string & /*id*/, const std::string & /*group*/, bool /*affiliate*/) {}
  // The server owning the group refused a served user's de-affiliation because the user is no member of it (TS 24.379
  // clause 9.2.2.3.3 steps 4 and 5): the user has left.
  virtual void registration_left(const std::string &id, const std::string &group) {
    registration_confirmed(id, group, false);
  }
  // Whether this server takes affiliations from its peers (it controls groups).
  [[nodiscard]] virtual bool registration_accepted() const = 0;
  // The user with the MC service ID (as the server finds it).
  virtual std::optional<PeerUser> registration_user_by_id(const std::string &id) = 0;
  // TS 24.379 clause 9.2.2.3.3 steps 4 and 5: whether a peer may affiliate the user to the group (a group of the GMS
  // controlled here, the user a member).
  virtual GroupAdmission registration_group_allowed(const std::string &group, const std::string &id,
                                                    const std::string &peer) = 0;
  // The value of a Warning header field with the text, from this server.
  [[nodiscard]] virtual std::string registration_warning(std::string_view text) const = 0;
  // TS 24.379 clause 9.2.2.3.3 step 10 a0: whether the group document forbids the user's de-affiliation.
  virtual bool deaffiliation_refused(const std::string &id, const std::string &group) = 0;
  // TS 24.379 clause 9.2.2.3.3 steps 10 a) and 11: the user, served by the peer at the client, is affiliated to the
  // group or no longer.
  virtual void peer_affiliation(const std::string &id, const std::string &client, const std::string &peer,
                                const std::string &group, bool affiliated) = 0;
  // RFC 6665 section 4.2.2: a NOTIFY of the event package "presence" in a peer's subscription dialog.
  virtual void registration_notify(const std::string &dialog, const std::string &state, const std::string &pidf) = 0;
};

//------------------------------------------------------------------------------
// The peer registration procedures, both sides.
class PeerRegistration {
public:
  PeerRegistration(PeerRegistrationHost &host, const ServiceProfile &service);

  // TS 24.379 clause 9.2.2.2.6: the changes of a served user's affiliations go to the servers owning the groups, one
  // PUBLISH per group (withdraw: every group de-affiliated; refresh: every affiliation published again).
  void publish(const PeerUser &user, bool withdraw = false, bool refresh = false);
  // The periodic repetition, so that a restarted peer learns the affiliations again.
  void refresh(std::uint64_t now);
  // TS 24.379 clause 9.2.2.3.3: a peer's affiliation status change of one of its users to one group.
  SipResponse receive(const SipMessage &message, const std::string &peer);
  // TS 24.379 clause 9.2.2.3.4: a peer's subscription to the affiliation status of one of its users in one group, or a
  // SUBSCRIBE in the dialog of one; nothing for a request of another procedure.
  std::optional<SipResponse> subscribe(const SipMessage &message, const std::string &peer);

  // A subscription's dialog is over (RFC 6665 section 4.2.2); false when it is none of these.
  bool subscription_ended(const std::string &dialog) { return subscriptions_.erase(dialog) > 0; }

private:
  // What was published for a served user: its client and, per group, the peer owning it.
  struct Published {
    std::string client;
    std::map<std::string, std::string> groups;
  };

  // A peer's subscription to the affiliation status of a user in a group, and the status last notified.
  struct Subscription {
    std::string group, user, peer;
    bool affiliated = false;
  };

  [[nodiscard]] std::string event_name(std::string_view suffix) const;
  [[nodiscard]] std::string info_body(const std::string &group, const std::string &id) const;
  [[nodiscard]] std::pair<std::string, std::string> info_of(const SipMessage &message) const;
  [[nodiscard]] bool no_member(const SipResponse &response) const;
  [[nodiscard]] bool affiliated(const Subscription &subscription);
  void notify(const std::string &dialog, Subscription &subscription, const std::string &publication_id,
              const std::string &state);
  void notify_changes();
  void publish_group(const std::string &id, const std::string &client, const std::string &group,
                     const std::string &name, bool affiliate, bool refresh);

  PeerRegistrationHost &host_;
  const ServiceProfile &service_;
  std::map<std::string, Published> published_;
  std::map<std::string, Subscription> subscriptions_; // by dialog
  std::uint64_t last_refresh_ = 0;
};
} // namespace mcx
