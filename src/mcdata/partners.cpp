//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The MCData servers of partner MC systems (TS 23.280 clause 10.14; mcdata.interconnection, parts/partners.hpp): a
// partner's server is a peer (split.cpp) that controls the groups homed in its system and the one-to-one communications
// its own users begin, and serves the users of its domain. This server is the controlling function of the rest: whether
// a request is passed on or handled here depends on its group or user, not only on the server's role. Member functions of
// DataServer.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19), TS 33.180 V19.4.0 (Rel-19), RFC 3261.

#include "data_server.hpp"
#include "regroup_sds.hpp"

#include "parts/user_kms.hpp"

namespace mcx {

//------------------------------------------------------------------------------
// The partners of mcdata.interconnection join the peers, by their domain. Only a server with both functions takes them:
// a partner's request may be for either.
void DataServer::partners_setup(const Json &service, bool disable_tls) {
  auto partners = configured_partners(service.value("interconnection", Json::object()), uri_domain(service_uri_),
                                      disable_tls, Service::mcdata);
  if (!partners.empty() && role_ != "both") throw std::runtime_error("mcdata.interconnection needs the role both");
  // Who has migrated, kept over a restart ("state_file"; without one it is lost with the process).
  migration_setup();
  migration_.open(service.value("interconnection", Json::object()).value("state_file", std::string{}));
  for (auto &[domain, partner] : partners)
    if (!peers_.emplace(domain, std::move(partner)).second)
      throw std::runtime_error("the MCData server " + domain + " has the name of a partner system");
}

//------------------------------------------------------------------------------
// Whether a request of a partner's server is refused, with 403 (Forbidden): it asserts the partner's PSI and speaks for
// a user of the partner or a group homed there (partner_request_refusal). A request within a communication or a
// subscription known here belongs to one accepted before.
std::optional<SipResponse> DataServer::partner_refused(const SipMessage &request, const std::string &peer) {
  if (!is_partner(peer)) return std::nullopt;
  if (request.method != "INVITE" && request.method != "MESSAGE" && request.method != "PUBLISH" &&
      request.method != "SUBSCRIBE" && request.method != "REFER")
    return std::nullopt;
  const auto &dialog = request.dialog_id;
  if (media_.contains(dialog) || ipcons_.contains(dialog) || dialog_relays_.contains(dialog) ||
      pre_relays_.contains(dialog) || alias_subscriptions_.contains(dialog) ||
      peer_alias_subscriptions_.contains(dialog))
    return std::nullopt;
  const auto *info_part = part(request, mcdata::info_mime);
  const auto info = info_part ? mcdata::parse_info(info_part->body) : mcdata::Info{};
  std::string asserted;
  try {
    asserted = asserted_identity(request);
  } catch (const std::exception &) {
    // no single identity: refused below
  }
  // The copy for the message store of a user served here may be of that user's own message (clause 21.3.1).
  const auto calling = part(request, mcdata::store_copy_mime) ? std::string{} : info.calling_user;
  // The function of a partner's constituent group sends to the group's members (clause 9.2.2.5.1 step 5 e)): the regroup is
  // in <mcdata-calling-group-id>, the partner's group in <associated-group-id>.
  const auto *regroup = partner_group_regroup(info.calling_group);
  const bool of_constituent = regroup && std::find(regroup->groups.begin(), regroup->groups.end(),
                                                   info.associated_group) != regroup->groups.end();
  const auto refusal = partner_request_refusal(peers_.at(peer), asserted, calling,
                                               of_constituent ? info.associated_group : info.calling_group,
                                               part(request, features::regroup_mime) != nullptr);
  if (!refusal) return std::nullopt;
  event("mcdata_partner_request_refused", {{"partner", peer}, {"method", request.method}, {"reason", *refusal}});
  return reject(403, "", info.calling_user, "from a partner");
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.3.3.4 2xx step 5) (9.2.4.3.4 and 24.3.2.1.2 likewise): "an MCData session identity mapped to the
// MCData session identity" of the controlling function: one of this server's for a partner's, since the SIP core routes
// only those of its own domain; between the servers of one system the identity stays as it is.
std::string DataServer::session_alias(const std::string &peer, const std::string &identity) {
  if (!is_partner(peer) || identity.empty()) return identity;
  for (const auto &[alias, session] : partner_sessions_)
    if (session.peer == peer && session.identity == identity) return alias;
  constexpr std::size_t kept = 1024;
  if (partner_session_order_.size() >= kept) {
    partner_sessions_.erase(partner_session_order_.front());
    partner_session_order_.pop_front();
  }
  const auto alias = session_identity({});
  partner_sessions_[alias] = {peer, identity};
  partner_session_order_.push_back(alias);
  return alias;
}

//------------------------------------------------------------------------------
// The user a one-to-one communication is for: one known here, or a user of a partner system, whose binding only that
// system knows (TS 24.282 clause 9.2.2.3.2 step 3: it answers 404 without one); nullptr for a user nobody here knows.
DataServer::User *DataServer::target_user(const std::string &id) {
  auto *user = by_id(id);
  if (user && user->peer.empty()) return user;
  if (const auto partner = partner_of(id); !partner.empty()) return &peer_served(id, partner);
  return user;
}

//------------------------------------------------------------------------------
// TS 24.282 clauses 9.2.2.3.2 step 3a, 9.2.3.3.4, 9.2.4.3.4, 10.2.4.3.2, 10.2.5.3.4 and 20.3.2 at the terminating
// participating function: a one-to-one communication of a partner's user is refused when the called user's profile does
// not accept that user, which the partner's controlling function cannot read. Between the servers of one system the
// controlling function has checked it.
std::optional<SipResponse> DataServer::partner_caller_refused(const User &target, const std::string &peer,
                                                              const mcdata::Info &info) {
  if (!is_partner(peer) || !info.request_type.starts_with("one-to-one-")) return std::nullopt;
  Json policy;
  try {
    policy = profile(target.id).value("mcdata", Json::object());
  } catch (const std::exception &) {
    return reject(404, "", target.id, "from a partner");
  }
  if (const auto list = policy.value("incoming_from", Json::array());
      !policy.value("incoming_any", false) && !list.empty() && !listed(list, info.calling_user))
    return reject(403, "230 one-to-one MCData communication not authorised from this originating user", target.id,
                  "from a partner");
  // Clause 11.1 step 9): an SDS session needs the right to transmit on both sides.
  if (info.request_type == "one-to-one-sds-session" && !policy.value("transmit_data", false))
    return reject(403, "221 user not authorised to initiate one-to-one SDS session", target.id, "from a partner");
  return std::nullopt;
}

//------------------------------------------------------------------------------
// TS 24.282 clauses 9.2.2.3.1 steps 7 and 8, 9.2.3.3.3, 9.2.4.3.3, 10.2.4.3.1 and 10.2.5.3.3 and TS 24.282 clause 6.2.8.1:
// what the profile of a served user and the configuration of this service do not allow in a request for a group of a
// partner system, whose controlling function cannot read them; that one checks the group document. payload: the size of
// an SDS in the request itself (signalling control plane). Requests to a server of this system are left to that server.
std::optional<SipResponse> DataServer::partner_right_missing(const User &user, const std::string &peer,
                                                             const mcdata::Info &info, bool data,
                                                             std::optional<std::size_t> payload) {
  if (!is_partner(peer) || !user.peer.empty()) return std::nullopt;
  const auto policy = mcdata_rights(user.id);
  if (data && !policy.value("transmit_data", false))
    return reject(403, "200 user not authorised to transmit data", user.id, info.request_type.c_str());
  if (payload)
    if (auto refused = sds_cplane_limit(cfg_.at("mcdata"), user, info.request_type, *payload)) return refused;
  // Clause 16.2A.3.2 step 3: an ad hoc group emergency alert of the partner system ended by a user of this one.
  if (info.adhoc_alert == false && !features::may_cancel_adhoc_alert({{"mcdata", policy}})) {
    auto refused = reject(403, "", user.id, "adhoc-alert-cancel");
    mcdata::Info answer;
    answer.adhoc_alert = true;
    refused.content_type = mcdata::info_mime;
    refused.body = mcdata::info_xml(answer);
    return refused;
  }
  if (info.adhoc_alert || info.request_uri.empty() || by_id(info.request_uri)) return std::nullopt;
  const auto state = [&](std::optional<bool> alert, std::optional<bool> emergency) {
    auto refused = reject(403, "", user.id, "partner-emergency");
    mcdata::Info answer;
    answer.request_type = info.request_type;
    answer.alert = alert;
    answer.emergency = emergency;
    refused.content_type = mcdata::info_mime;
    refused.body = mcdata::info_xml(answer);
    return refused;
  };
  if (info.emergency == true && !priority_authorised(user.id, info.request_uri, true, true))
    return reject_priority(user.id, true, info.request_type);
  if (info.imminent_peril == true && !priority_authorised(user.id, info.request_uri, false, true))
    return reject_priority(user.id, false, info.request_type);
  if (info.alert == true && !alert_authorised(user.id, info.request_uri)) return state(false, std::nullopt);
  if (info.emergency == false && !policy.value("emergency_group_cancel", false))
    return state(info.alert == false ? std::optional(true) : std::nullopt, true);
  if (info.alert == false && info.emergency != false && !policy.value("alert_cancel", false))
    return state(true, std::nullopt);
  if (info.imminent_peril == false && !policy.value("imminent_peril_cancel", false))
    return reject(403, "", user.id, "partner-imminent-peril");
  return std::nullopt;
}

//------------------------------------------------------------------------------
// TS 24.282 clauses 8.3.2.4 step 4, 8.3.2.3 and 8.3.2.8 step 3 leave the originating user's right about another user's
// affiliations to that user's server, which in a partner system cannot read it: it is checked before the request leaves.
bool DataServer::partner_affiliation_refused(const std::string &originator, const std::string &peer,
                                             bool (*right)(const Json &)) {
  return is_partner(peer) && !right(mcdata_rights(originator));
}

//------------------------------------------------------------------------------
// The controlling MCData server of a request of a served user, or empty when it is this one: a one-to-one communication
// is controlled in the system of the user who begins it, a group's in the group's home system, and a disposition
// notification goes where the communication was controlled: the group's system, or that of the user it is for (target).
std::string DataServer::controller_of_request(const mcdata::Info &info, mcdata::MessageType type,
                                              const std::string &target) const {
  if (type == mcdata::MessageType::SdsNotification || type == mcdata::MessageType::FdNotification)
    return controller_for(info.calling_group.empty() ? target : info.calling_group);
  if (info.request_type.starts_with("one-to-one-")) return controller_;
  // Clause 9.2.2.3.1 step 4 a): an SDS on a regroup with a partner goes to the function of the sender's own group first.
  if (type == mcdata::MessageType::SdsSignalling && info.request_type == "group-sds")
    return controller_for(features::sds_group_to_ask(
        info.request_uri, info.associated_group,
        !partner_of(info.request_uri).empty() || !partner_of(info.associated_group).empty()));
  return controller_for(info.request_uri);
}

//------------------------------------------------------------------------------
// TS 24.282 clauses 9.2.2.4.2 steps 5 to 7 and 10.2.4.4.2 steps 10 to 16: a one-to-one standalone SDS or an FD request
// over HTTP (what: "sds" or "fd") to a user of a partner system. Whether the user is
// reachable and accepts it is known there only (clauses 9.2.2.3.2 and 10.2.4.3.2), so the sender is answered once the partner has
// answered: 202 (Accepted), the message then kept for the sender's message store (clause 21.3.1), or the partner's
// refusal with its Warning header fields and its KMS Redirect Response (TS 33.180 clause 5.2.8.2.3).
SipResponse DataServer::data_to_partner(const SipMessage &request, const User &sender, const User &target,
                                        const mcdata::Info &info, const std::vector<BodyPart> &binary,
                                        const std::string &what, const std::string &message_id,
                                        const std::string &conversation, const std::string &file_url) {
  deliver(target, info, binary, what, {},
          [this, id = request.transaction_id, sender = sender.id, target = target.id, info, binary, message_id,
           conversation, file_url](const SipResponse &answer) {
            pending_.push_back([=, this] {
              SipResponse passed;
              passed.status_code = answer.status_code;
              passed.reason = answer.reason;
              if (answer.status_code / 100 == 2) {
                passed.status_code = 202;
                passed.reason = "Accepted";
                store_communication(sender, {target}, info, binary, message_id, conversation, file_url);
              } else {
                held_.erase({target, message_id});
                dispatched_.erase(message_id);
                transfers_.erase(message_id);
                for (const auto &header : answer.headers)
                  if (header.name == "Warning") passed.headers.push_back(header);
                if (answer.content_type == keying::krr_mime) {
                  passed.content_type = answer.content_type;
                  passed.body = answer.body;
                }
              }
              sip_.respond(id, passed);
            });
          });
  SipResponse deferred;
  deferred.status_code = 100;
  deferred.deferred = true;
  return deferred;
}

//------------------------------------------------------------------------------
// TS 33.180 clause 5.2.8.2.3 Case D (annex D.4): the 488 (Not Acceptable Here) with a KMS Redirect Response to a
// one-to-one communication whose PCK (mikey) is not made for the KMS of the called user, or nothing. The KMS of a
// partner's user is the partner's (kms_uri), when configured.
std::optional<SipResponse> DataServer::kms_redirected(const std::string &mikey, const User &sender,
                                                      const std::string &target) {
  if (mikey.empty()) return std::nullopt;
  std::string kms;
  try {
    if (const auto partner = partner_of(target); !partner.empty())
      kms = peers_.at(partner).kms_uri;
    else if (auto configured = configured_user_kms(cfg_.value("security", Json::object()), "mcdata_id", target))
      kms = *configured;
    else if (keys_)
      kms = keys_->kms_uri_of(target);
  } catch (const std::exception &) {
    return std::nullopt;
  }
  const auto redirect = kms_redirect_document(mikey, kms, service_uri_);
  if (!redirect) return std::nullopt;
  SipResponse response;
  response.status_code = 488;
  response.content_type = keying::krr_mime;
  response.body = *redirect;
  count("kms_redirects");
  event("mcdata_kms_redirect_sent", {{"user_id", sender.id}, {"target", target}, {"kms", kms}});
  return response;
}

} // namespace mcx
