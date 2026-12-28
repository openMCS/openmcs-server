//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Files distributed over HTTP between interconnected MCData systems (member functions of DataServer, declared in
// data_server.hpp): the links and the records of distributions a partner system controls.
//
// A user downloads from the media storage function of the user's own system only (reference points MCData-FD-5 and
// MCData-FD-6, TS 23.282 clause 6.6.3.1.4). A link that comes from a partner is therefore replaced on arrival by one of
// this system's own function, which fetches the file from the partner's at the first download
// (services/internal/common/partner_files.go); everything behind this point only sees own links.
//
// Specifications: TS 24.282 V19.7.0 (Rel-19), TS 23.282 V19.10.0 (Rel-19).

#include "data_server.hpp"

namespace mcx {

//------------------------------------------------------------------------------
// Helper: the link of this system's media storage function for a file named by a partner; empty when the partner has no
// such file or cannot be reached.
std::string DataServer::partner_file(const std::string &peer, const std::string &url) {
  const auto &common = cfg_.at("common");
  try {
    const auto reply =
        http_.request("POST", file_distribution().value("content_server_internal", std::string{}) + "/internal/partner-files",
                      Json{{"partner", peers_.at(peer).domain}, {"url", url}}.dump(),
                      {{"Content-Type", "application/json"}}, common.at("client_id"), common.at("secret"));
    if (reply.status == 200) return Json::parse(reply.body).at("location").get<std::string>();
    event("mcdata_partner_file_refused", {{"server", peer}, {"status", reply.status}});
  } catch (const std::exception &error) {
    event("mcdata_partner_file_refused", {{"server", peer}, {"reason", error.what()}});
  }
  return {};
}

//------------------------------------------------------------------------------
// Replaces the links in a request of a partner by own ones; or its refusal when the file does not exist (TS 24.282 clause
// 10.2.4.4.2 step 7b). A termination names the file of a distribution known here, which may be gone already.
std::optional<SipResponse> DataServer::partner_file_links(SipMessage &request, const std::string &peer) {
  for (auto &body : request.parts) {
    if (body.content_type != mcdata::signalling_mime || body.body.empty()) continue;
    const auto type = mcdata::message_type(body.body);
    if (type == mcdata::MessageType::FdSignalling) {
      mcdata::FdSignalling fd;
      try {
        fd = mcdata::decode_fd_signalling(body.body);
      } catch (const std::exception &) {
        continue; // refused with the reason by its procedure
      }
      if (fd.file_url.empty()) continue;
      const auto known = transfers_.find(mcdata::uuid_text(fd.message));
      auto link = known != transfers_.end() && known->second.peer == peer ? known->second.file_url : partner_file(peer, fd.file_url);
      if (link.empty()) return reject(403, "212 file referenced by file URL does not exist", {}, "fd from a partner");
      fd.file_url = std::move(link);
      body.body = mcdata::encode(fd);
    } else if (type == mcdata::MessageType::FdHttpTermination) {
      auto termination = mcdata::decode_fd_http_termination(body.body);
      const auto *transfer = transfer_released(&body);
      if (!transfer || termination.file_url.empty()) continue;
      termination.file_url = transfer->file_url;
      body.body = mcdata::encode(termination);
    }
  }
  return std::nullopt;
}

//------------------------------------------------------------------------------
// Helper: the distribution an FD HTTP TERMINATION is about, nullptr for another message or an unknown distribution.
const DataServer::FileTransfer *DataServer::transfer_released(const BodyPart *signalling) const {
  if (!signalling || signalling->body.empty() ||
      mcdata::message_type(signalling->body) != mcdata::MessageType::FdHttpTermination)
    return nullptr;
  const auto found =
      transfers_.find(mcdata::uuid_text(mcdata::decode_fd_http_termination(signalling->body).message));
  return found == transfers_.end() ? nullptr : &found->second;
}

//------------------------------------------------------------------------------
// The record of a distribution over HTTP controlled by a partner, sent by or to (recipient) a user served here: for the
// list of deferred communications (TS 24.282 clause 11.3.3.2) and for its release. The partner runs its timers; the
// record outlasts them.
void DataServer::partner_transfer(const std::string &peer, const mcdata::Info &info, const std::string &signalling,
                                  const std::string &originator, const std::string &recipient) {
  const auto fd = mcdata::decode_fd_signalling(signalling);
  if (fd.file_url.empty()) return;
  const auto [entry, added] = transfers_.try_emplace(mcdata::uuid_text(fd.message));
  auto &transfer = entry->second;
  if (!added && transfer.peer != peer) return; // a Message ID of another distribution
  if (added) {
    transfer.peer = peer;
    transfer.originator = originator;
    transfer.group = info.calling_group.empty() && info.request_type == "group-fd" ? info.request_uri : info.calling_group;
    transfer.file_url = fd.file_url;
    transfer.conversation = mcdata::uuid_text(fd.conversation);
    transfer.signalling = signalling;
    transfer.expires = monotonic_ms() + file_availability(fd) + file_distribution().value("extension_ms", 60000u) +
                       service_config_.value("max_file_availability_s", 600u) * 1000ull;
  }
  if (!recipient.empty()) transfer.recipients.insert(recipient);
}

//------------------------------------------------------------------------------
// TS 24.282 clause 11.3.3.2: a user served here defers, or no longer defers, a file whose distribution a partner controls
// (sent: the user's FD NOTIFICATION, passed on), or the partner tells that the file is no longer available.
void DataServer::partner_notification(const std::string &signalling, const std::string &user, const std::string &peer,
                                      bool sent) {
  const auto message = sent ? mcdata::decode_fd_notification(signalling).message
                            : mcdata::decode_fd_network_notification(signalling).message;
  const auto found = transfers_.find(mcdata::uuid_text(message));
  if (found == transfers_.end() || found->second.peer != peer || !found->second.recipients.contains(user)) return;
  record_deferral(user, found->first, found->second,
                  sent ? mcdata::decode_fd_notification(signalling).type : mcdata::FdNotificationType::Completed);
}

} // namespace mcx
