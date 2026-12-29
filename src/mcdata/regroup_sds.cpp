//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// A group standalone SDS over the signalling control plane on a regroup with the groups of partner MCData systems
// (member functions of DataServer, declared in data_server.hpp), the one group communication for which TS 24.282 has a
// non-controlling function:
//
//   sender -> own system -> system owning the sender's group -> system controlling the regroup -> systems owning the others
//             9.2.2.3.1      9.2.2.5.2                          9.2.2.4.2 step 6 l)               9.2.2.5.1
//
// Each system sends to the members of its own groups; the controlling one does so for its groups itself. Where the
// specification leaves a point open, this coding takes:
//   - a group without a partner in the regroup is served as any other (sds.cpp); so is a regroup of users;
//   - a user in several of the groups gets the message once: the server that serves the user drops a second copy
//     (regroup_copy_seen);
//   - a member of a group who is of a third system, with no group in the regroup, was never told of it and is left out;
//   - the regroup's identity stays in <mcdata-calling-group-id>, so the disposition notifications go to the controlling
//     function, which accepts them of the users a partner has published as affiliated with the regroup (may_report).
//
// Specifications: TS 24.282 V19.7.0 (Rel-19) clauses 9.2.2.3.1, 9.2.2.4.1.2, 9.2.2.4.2, 9.2.2.5.1, 9.2.2.5.2 and 6.3.4.

#include "data_server.hpp"
#include "regroup_sds.hpp"

namespace mcx {

//------------------------------------------------------------------------------
// The regroup of groups with an identity in which a partner system takes part, or nullptr.
const DataServer::RegroupState *DataServer::partner_group_regroup(const std::string &tgi) const {
  const auto held = regroups_.find(tgi);
  if (held == regroups_.end() || held->second.groups.empty()) return nullptr;
  return held->second.controller.empty() && held->second.partners.empty() ? nullptr : &held->second;
}

//------------------------------------------------------------------------------
// Whether a user served here has had the message on a regroup already, as a member of another of its groups; it counts
// as had from now on.
bool DataServer::regroup_copy_seen(const std::string &id, const std::vector<BodyPart> &binary) {
  const auto signalling = std::find_if(binary.begin(), binary.end(), [](const BodyPart &body) {
    return body.content_type == mcdata::signalling_mime && !body.body.empty();
  });
  if (signalling == binary.end()) return false;
  const auto copy = std::make_pair(id, mcdata::uuid_text(mcdata::decode_sds_signalling(signalling->body).message));
  if (!regroup_copies_.insert(copy).second) return true;
  regroup_copy_order_.push_back(copy);
  constexpr std::size_t kept = 4096;
  if (regroup_copy_order_.size() > kept) {
    regroup_copies_.erase(regroup_copy_order_.front());
    regroup_copy_order_.pop_front();
  }
  return false;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.5.1 step 5 and clause 9.2.2.5.2 (after the 202), clause 6.3.4: the message to each affiliated
// member of a constituent group of this system but the sender, the group in <associated-group-id> and the regroup in
// <mcdata-calling-group-id>. Returns the members addressed.
std::set<std::string> DataServer::regroup_sds_members(const std::string &tgi, const RegroupState &regroup,
                                                      const std::string &group, mcdata::Info info,
                                                      const std::vector<BodyPart> &binary) {
  std::set<std::string> addressed;
  const auto document = fetch_group_document(group);
  if (!document) return addressed;
  info.calling_group = tgi;
  info.associated_group = group;
  std::vector<std::string> stored;
  for (const auto &member : document->value("mcdata", Json::object()).value("members", Json::array())) {
    const auto *target = affiliated_member(member, group, info.calling_user);
    if (!target) continue;
    if (is_partner(target->peer)) {
      const bool takes_part = target->peer == regroup.controller || regroup.partners.contains(target->peer) ||
                              std::any_of(regroup.groups.begin(), regroup.groups.end(),
                                          [&](const auto &other) { return partner_of(other) == target->peer; });
      if (!takes_part) continue;
    } else if (regroup_copy_seen(target->id, binary)) {
      continue;
    } else {
      stored.push_back(target->id);
    }
    addressed.insert(target->id);
    deliver(*target, info, binary, "sds");
  }
  const auto signalling = mcdata::decode_sds_signalling(binary.front().body);
  store_communication(info.calling_user, stored, info, binary, mcdata::uuid_text(signalling.message),
                      mcdata::uuid_text(signalling.conversation), {}, Copies::incoming);
  event("mcdata_regroup_sds_delivered", {{"regroup", tgi},
                                         {"group_id", group},
                                         {"message_id", mcdata::uuid_text(signalling.message)},
                                         {"recipients", addressed}});
  return addressed;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.4.1.2 steps 2 to 8 and clause 9.2.2.5.2 steps 4 to 10: the MESSAGE between the functions.
void DataServer::regroup_sds_send(const std::string &partner, mcdata::Info info, const std::vector<BodyPart> &binary,
                                  SipResponseHandler answered) {
  info.access_token.clear();
  std::vector<BodyPart> parts{{mcdata::info_mime, mcdata::info_xml(info)}};
  parts.insert(parts.end(), binary.begin(), binary.end());
  const std::string icsi = mcdata::sds_icsi;
  const auto [type, body] = message_body(parts, "mcdata-" + random_id());
  sip_.request("MESSAGE", peers_.at(partner).service_uri, type, body,
               towards_peer(partner, {{"Accept-Contact", "*;+g.3gpp.mcdata.sds;require;explicit"},
                                      {"Accept-Contact", "*;+g.3gpp.icsi-ref=\"" + url_encode(icsi) +
                                                             "\";require;explicit"},
                                      {"P-Asserted-Service", icsi}}),
               std::move(answered));
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.4.2 steps 4, 6 j), 6 l), 7 and 8 at the controlling function of the regroup: one MESSAGE to the
// function of each partner's group except the calling one (calling: the constituent group that speaks for the sender),
// the members of this system's own groups served here, and the 202 (Accepted).
SipResponse DataServer::regroup_sds_controlling(const std::string &tgi, const User &sender, mcdata::Info info,
                                                const std::string &calling, const std::vector<BodyPart> &binary) {
  const auto regroup = *partner_group_regroup(tgi);
  if (!features::constituent_speaks(regroup.groups, calling, sender.peer.empty()))
    return reject(403, "120 user is not affiliated to this group", sender.id, "regroup-sds");
  const auto signalling = mcdata::decode_sds_signalling(binary.front().body);
  const auto message_id = mcdata::uuid_text(signalling.message);
  info.calling_user = sender.id;
  Dispatched sent;
  sent.originator = sender.id;
  sent.group = tgi;
  sent.deadline = monotonic_ms() + disposition_wait_ms();
  sent.disposition = signalling.disposition;
  // The recipients in the partner systems are those the partners have published.
  for (const auto &id : regroup.affiliated)
    if (id != sender.id) sent.recipients.insert(id);
  if (signalling.disposition != mcdata::DispositionRequest::None) dispatched_[message_id] = sent;
  const auto addressed =
      features::groups_to_address(regroup.groups, calling, [this](const auto &group) { return partner_of(group); });
  for (const auto &group : addressed) {
    const auto partner = partner_of(group);
    auto onward = info;
    onward.request_uri = group;
    onward.calling_group = tgi;
    onward.associated_group.clear();
    regroup_sds_send(partner, onward, binary, [this, tgi, group, partner, message_id](const SipResponse &answer) {
      if (answer.status_code < 200) return;
      event("mcdata_regroup_sds_answered", {{"regroup", tgi},
                                            {"group_id", group},
                                            {"partner", partner},
                                            {"message_id", message_id},
                                            {"status", answer.status_code}});
    });
  }
  std::set<std::string> served;
  for (const auto &group : regroup.groups)
    if (partner_of(group).empty()) served.merge(regroup_sds_members(tgi, regroup, group, info, binary));
  if (addressed.empty() && served.empty() && calling.empty())
    return reject(403, "198 no users are affiliated to this group", sender.id, "regroup-sds");
  count("sds_group");
  info.calling_group = tgi;
  if (sender.peer.empty() && (calling.empty() || partner_of(calling).empty())) // else its participating function has it
    store_communication(sender.id, {}, info, binary, message_id, mcdata::uuid_text(signalling.conversation), {},
                        Copies::outgoing);
  event("mcdata_regroup_sds", {{"user_id", sender.id},
                               {"regroup", tgi},
                               {"calling_group", calling},
                               {"groups", addressed},
                               {"recipients", served},
                               {"message_id", message_id}});
  SipResponse response;
  response.status_code = 202;
  response.reason = "Accepted";
  return response;
}

//------------------------------------------------------------------------------
// TS 24.282 clause 9.2.2.5.2 at the non-controlling function of the sender's group (group), or where this server also controls
// the regroup: the group's checks, then the message to the controlling function with the group in
// <mcdata-calling-group-id>. Its 202 (Accepted) is passed back and the group's other members get the message; a refusal
// is passed back as it is and nobody gets it.
SipResponse DataServer::regroup_sds(const SipMessage &request, const User &sender, mcdata::Info info,
                                    const std::vector<BodyPart> &binary, std::size_t size) {
  const auto tgi = info.request_uri;
  const auto regroup = *partner_group_regroup(tgi);
  const auto group = info.associated_group;
  info.calling_user = sender.id;
  if (!features::constituent_speaks(regroup.groups, group, sender.peer.empty() && regroup.controller.empty()) ||
      (!group.empty() && !partner_of(group).empty()))
    return reject(403, "120 user is not affiliated to this group", sender.id, "regroup-sds");
  if (!group.empty()) {
    const auto document = group_document(group);
    if (!document) return reject(404, unknown_group(group), sender.id, "regroup-sds");
    if (const auto refusal =
            features::group_sds_refusal(*document, sender.id, size, affiliated(sender.id, group), true))
      return reject(refusal->status, refusal->warning, sender.id, "regroup-sds");
  }
  if (regroup.controller.empty()) return regroup_sds_controlling(tgi, sender, info, group, binary);
  auto onward = info;
  onward.calling_group = group;
  event("mcdata_regroup_sds_passed_on",
        {{"user_id", sender.id}, {"regroup", tgi}, {"group_id", group}, {"partner", regroup.controller}});
  regroup_sds_send(regroup.controller, onward, binary,
                   [this, id = request.transaction_id, tgi, group, info, binary, own = sender.peer.empty(),
                    regroup](const SipResponse &answer) {
                     if (answer.status_code < 200) return;
                     pending_.push_back([=, this] {
                       SipResponse passed;
                       passed.status_code = answer.status_code;
                       passed.reason = answer.reason;
                       for (const auto &header : answer.headers)
                         if (header.name == "Warning") passed.headers.push_back(header);
                       sip_.respond(id, passed);
                       // A partner that no longer knows its regroup has restarted: it is over here too.
                       if (answer.status_code == 404) regroup_end_here(tgi);
                       if (answer.status_code / 100 != 2) return;
                       if (own) {
                         auto stored = info;
                         stored.calling_group = tgi;
                         const auto signalling = mcdata::decode_sds_signalling(binary.front().body);
                         store_communication(info.calling_user, {}, stored, binary,
                                             mcdata::uuid_text(signalling.message),
                                             mcdata::uuid_text(signalling.conversation), {}, Copies::outgoing);
                       }
                       regroup_sds_members(tgi, regroup, group, info, binary);
                     });
                   });
  SipResponse deferred;
  deferred.status_code = 100;
  deferred.deferred = true;
  return deferred;
}

//------------------------------------------------------------------------------
// A group SDS on a regroup between the functions of two systems, or nothing for any other request:
//   - clause 9.2.2.4.2 step 6 with NOTE 5: the partner's group in <mcdata-calling-group-id> speaks for the sender, who may
//     be a user of this system (the message then goes there and comes back), on a regroup controlled here;
//   - clause 9.2.2.5.1: the controlling function of the regroup in <mcdata-calling-group-id> addresses a group of this
//     system: 200 (OK), then its members.
std::optional<SipResponse> DataServer::regroup_sds_from_partner(const SipMessage &request, const mcdata::Info &info,
                                                                const std::string &peer) {
  if (!is_partner(peer) || info.request_type != "group-sds" || info.calling_group.empty() || info.calling_user.empty())
    return std::nullopt;
  const auto *signalling = part(request, mcdata::signalling_mime);
  const auto *data = part(request, mcdata::payload_mime);
  if (!signalling || !data) return std::nullopt;
  const std::vector<BodyPart> binary{*signalling, *data};
  if (partner_of(info.calling_group) != peer || !partner_of(info.request_uri).empty() || by_id(info.request_uri))
    return std::nullopt; // for a user, or of a group of another system
  if (const auto *held = partner_group_regroup(info.request_uri); held && held->controller.empty()) {
    const auto *sender = by_id(info.calling_user);
    if (!sender) {
      const auto home = partner_of(info.calling_user);
      sender = &peer_served(info.calling_user, home.empty() ? peer : home, info.client_id);
    }
    return regroup_sds_controlling(info.request_uri, *sender, info, info.calling_group, binary);
  }
  const auto *held = partner_group_regroup(info.calling_group);
  if (held && held->controller == peer &&
      std::find(held->groups.begin(), held->groups.end(), info.request_uri) != held->groups.end()) {
    pending_.push_back([this, tgi = info.calling_group, regroup = *held, group = info.request_uri, info, binary] {
      regroup_sds_members(tgi, regroup, group, info, binary);
    });
    SipResponse response;
    response.status_code = 200;
    return response;
  }
  // The regroup has ended here, or this server has restarted: the message is not one for the group itself.
  if (ended_regroups_.contains(info.request_uri) || ended_regroups_.contains(info.calling_group) ||
      partner_of(info.calling_user) != peer || fetch_group_document(info.request_uri))
    return reject(404, "163 the group identity indicated in the request does not exist", info.calling_user,
                  "regroup-sds");
  return std::nullopt;
}

} // namespace mcx
