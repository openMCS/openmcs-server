//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The MCPTT gateway server (gateway.hpp): the requests outside calls (MESSAGE, PUBLISH, ...) and the subscriptions.
//
// Specifications: TS 24.379 V19.7.0 (Rel-19) clause 6.8, RFC 3261, RFC 6665.

#include "gateway.hpp"

#include "mcx/http.hpp"
#include "mcx/warning.hpp"

#include <charconv>

namespace mcx::gateway {
namespace {
// RFC 6665 section 4.1.2.1: how long a subscription lasts without Expires (a local choice, the servers' default), and
// how long after its end the gateway still knows it.
constexpr unsigned default_expires_s = 3600;
constexpr std::uint64_t subscription_grace_ms = 30000;

//------------------------------------------------------------------------------
// Helper: the seconds of an Expires header field, or nothing when it is malformed.
std::optional<unsigned> expires_of(const std::vector<SipHeader> &headers) {
  const auto value = get_header(headers, "Expires");
  if (value.empty()) return default_expires_s;
  unsigned seconds = 0;
  const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), seconds);
  return error == std::errc() && end == value.data() + value.size() ? std::optional(seconds) : std::nullopt;
}

//------------------------------------------------------------------------------
// Helper: the bodies of a request as its content type and body.
std::pair<std::string, std::string> body_of(const std::vector<BodyPart> &parts) {
  return parts.empty() ? std::pair<std::string, std::string>{} : message_body(parts, "mcx-" + random_id());
}
} // namespace

//------------------------------------------------------------------------------
void Gateway::respond(Side side, const std::string &transaction, const SipResponse &response) {
  if (transaction.empty()) return;
  schedule([this, side, transaction, response] { sip(side).respond(transaction, response); });
}

//------------------------------------------------------------------------------
// A request received on a side: of a call or a subscription under way, or a new one (TS 24.379 clauses 6.8.2, 6.8.3).
SipResponse Gateway::incoming(Side side, const SipMessage &message) {
  if (!message.protection_error.empty()) {
    // TS 24.379 clauses 6.6.2.4.2 and 6.6.3.4.2: "139 ..." or "140 ...".
    auto response = refuse(side, message, 403, message.protection_error);
    if (message.protection_error.starts_with("139 ") || message.protection_error.starts_with("140 "))
      response.headers = {{"Warning", warning_value(sides_[at(side)].host, message.protection_error)}};
    return response;
  }
  if (const auto call = calls_[at(side)].find(message.dialog_id); call != calls_[at(side)].end()) {
    if (!trusted(side, message, call->second->partner)) return refuse(side, message, 403, "not of the call's system");
    return call_request(side, message, call->second);
  }
  if (const auto found = subscriptions_[at(side)].find(message.dialog_id); found != subscriptions_[at(side)].end()) {
    if (!trusted(side, message, found->second->partner))
      return refuse(side, message, 403, "not of the subscription's system");
    return subscription_request(side, message, found->second);
  }
  SipResponse refusal;
  auto *partner = admit(side, message, refusal);
  if (!partner) return refusal;
  const auto target = *partner->topology.target(side, message.request_uri);
  if (message.method == "INVITE") return start_call(side, message, *partner, target);
  if (message.method == "SUBSCRIBE") return start_subscription(side, message, *partner, target);
  if (message.method == "MESSAGE" || message.method == "PUBLISH" || message.method == "REFER")
    return pass_request(side, message, *partner, target);
  SipResponse response;
  response.status_code = message.method == "OPTIONS" ? 200 : 481;
  return response;
}

//------------------------------------------------------------------------------
// TS 24.379 clauses 6.8.2 and 6.8.3 step 4: a request outside a dialog forwarded, answered as the other side answers.
SipResponse Gateway::pass_request(Side side, const SipMessage &message, Partner &partner, const std::string &target) {
  const auto [type, body] = body_of(parts_for(side, partner, message.parts));
  const auto other = opposite(side);
  sip(other).request(message.method, target, type, body, request_headers_for(side, partner, message.headers),
                     [this, side, other, &partner, id = message.transaction_id](const SipResponse &answer) {
                       if (answer.status_code >= 200) respond(side, id, response_for(other, partner, answer));
                     });
  ++passed_;
  event("request_passed", {{"method", message.method},
                           {"partner", partner.domain},
                           {"direction", side == Side::internal ? "outgoing" : "incoming"}});
  SipResponse response;
  response.deferred = true;
  return response;
}

//------------------------------------------------------------------------------
// A new subscription: one towards the other side, whose answer and NOTIFYs come back.
SipResponse Gateway::start_subscription(Side side, const SipMessage &message, Partner &partner,
                                        const std::string &target) {
  SipResponse response;
  const auto expires = expires_of(message.headers);
  const auto package = std::string(get_header(message.headers, "Event"));
  if (!expires || package.empty()) {
    response.status_code = package.empty() ? 489 : 400;
    return response;
  }
  auto subscription = std::make_shared<Subscription>();
  subscription->partner = &partner;
  subscription->subscriber = side;
  subscription->event = package;
  subscription->dialogs[at(side)] = message.dialog_id;
  subscription->deadline = monotonic_ms() + *expires * 1000ULL + subscription_grace_ms;
  auto headers = request_headers_for(side, partner, message.headers);
  // The engine writes these two.
  std::erase_if(headers, [](const SipHeader &header) { return header.name == "Event" || header.name == "Expires"; });
  const auto [type, body] = body_of(parts_for(side, partner, message.parts));
  const auto other = opposite(side);
  subscription->dialogs[at(other)] = sip(other).subscribe(
      target, package, *expires, headers,
      [this, side, other, weak = std::weak_ptr(subscription), id = message.transaction_id](const SipResponse &answer) {
        if (answer.status_code < 200) return;
        schedule([this, side, other, weak, id, answer] {
          const auto held = weak.lock();
          if (!held) return;
          sip(side).respond(id, response_for(other, *held->partner, answer));
          if (answer.status_code >= 300) {
            for (const auto &notification : held->held) {
              SipResponse gone;
              gone.status_code = 481;
              sip(other).respond(notification.transaction, gone);
            }
            end_subscription(held);
            return;
          }
          held->accepted = true;
          for (const auto &notification : std::exchange(held->held, {})) pass_notification(held, notification);
        });
      },
      type, body);
  for (const auto one : {Side::internal, Side::external})
    subscriptions_[at(one)][subscription->dialogs[at(one)]] = subscription;
  ++passed_;
  event("subscription_passed", {{"event", package},
                                {"partner", partner.domain},
                                {"direction", side == Side::internal ? "outgoing" : "incoming"}});
  response.deferred = true;
  return response;
}

//------------------------------------------------------------------------------
// A request of a subscription: the notifier's NOTIFY goes to the subscriber (after the 2xx to the SUBSCRIBE, RFC 6665
// section 4.4.1), the subscriber's refresh or removal to the notifier; each is answered as the other side answers.
SipResponse Gateway::subscription_request(Side side, const SipMessage &message, const SubscriptionPtr &subscription) {
  SipResponse response;
  response.deferred = true;
  auto &partner = *subscription->partner;
  if (message.method == "NOTIFY" && side != subscription->subscriber) {
    Subscription::Held notification{std::string(get_header(message.headers, "Subscription-State")),
                                    parts_for(side, partner, message.parts),
                                    headers_for(side, partner, message.headers), message.transaction_id};
    std::erase_if(notification.headers, [](const SipHeader &header) {
      return header.name == "Event" || header.name == "Subscription-State";
    });
    if (subscription->accepted)
      pass_notification(subscription, notification);
    else
      subscription->held.push_back(std::move(notification));
    return response;
  }
  if (message.method != "SUBSCRIBE" || side != subscription->subscriber) {
    response.deferred = false;
    response.status_code = 405;
    return response;
  }
  const auto expires = expires_of(message.headers);
  if (!expires) {
    response.deferred = false;
    response.status_code = 400;
    return response;
  }
  subscription->deadline = monotonic_ms() + *expires * 1000ULL + subscription_grace_ms;
  const auto [type, body] = body_of(parts_for(side, partner, message.parts));
  const auto other = opposite(side);
  sip(other).request_in_dialog(subscription->dialogs[at(other)], "SUBSCRIBE", type, body,
                               headers_for(side, partner, message.headers),
                               [this, side, other, &partner, id = message.transaction_id](const SipResponse &answer) {
                                 if (answer.status_code >= 200) respond(side, id, response_for(other, partner, answer));
                               });
  return response;
}

//------------------------------------------------------------------------------
void Gateway::pass_notification(const SubscriptionPtr &subscription, const Subscription::Held &notification) {
  const auto to = subscription->subscriber, from = opposite(to);
  const auto [type, body] = body_of(notification.parts);
  try {
    sip(to).notify(subscription->dialogs[at(to)], subscription->event, notification.state, type, body,
                   notification.headers,
                   [this, to, from, partner = subscription->partner,
                    id = notification.transaction](const SipResponse &answer) {
                     if (answer.status_code >= 200) respond(from, id, response_for(to, *partner, answer));
                   });
  } catch (const std::exception &error) {
    event("notification_failed", {{"event", subscription->event}, {"reason", error.what()}});
    SipResponse gone;
    gone.status_code = 481;
    respond(from, notification.transaction, gone);
  }
  if (notification.state.starts_with("terminated")) end_subscription(subscription);
}

//------------------------------------------------------------------------------
void Gateway::end_subscription(const SubscriptionPtr &subscription) {
  const auto held = subscription; // the maps may hold the last references but the caller's
  for (const auto side : {Side::internal, Side::external}) subscriptions_[at(side)].erase(held->dialogs[at(side)]);
}
} // namespace mcx::gateway
