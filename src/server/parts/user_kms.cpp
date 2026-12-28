//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The KMS of a user and the KMS Redirect Response (user_kms.hpp).
//
// Specifications: TS 33.180 V19.4.0 (Rel-19), TS 24.484 V19.6.0 (Rel-19).

#include "parts/user_kms.hpp"

#include "mcx/key_client.hpp"
#include "mcx/key_documents.hpp"
#include "mcx/runtime.hpp"

#include <ctime>
#include <fstream>
#include <stdexcept>

namespace mcx {

//------------------------------------------------------------------------------
// Helper: the kms_uri of the user in the site configuration document.
std::optional<std::string> configured_user_kms(const nlohmann::json &security, std::string_view id_claim,
                                               std::string_view id) {
  const auto file = security.value("user_kms_file", std::string{});
  if (file.empty()) return std::nullopt;
  try {
    std::ifstream input(file);
    if (!input) throw std::runtime_error("unreadable");
    return site_user_kms(nlohmann::json::parse(input), id_claim, id);
  } catch (const std::exception &error) {
    event("user_kms_unavailable", {{"file", file}, {"reason", error.what()}});
    return std::nullopt;
  }
}

//------------------------------------------------------------------------------
// TS 33.180 annex D.4: the KRR; an I_MESSAGE that cannot be read is left to the receiver.
std::optional<std::string> kms_redirect_document(const std::string &mikey, const std::string &user_kms,
                                                 const std::string &creator) {
  std::pair<std::string, std::string> receiver;
  try {
    receiver = KeyClient::receiver(mikey);
  } catch (const std::exception &) {
    return std::nullopt;
  }
  if (!kms_redirect_needed(receiver.second, user_kms)) return std::nullopt;
  keying::KmsRedirect redirect{creator,        KeyClient::initiator(mikey), KeyClient::initiator_kms(mikey),
                               receiver.first, receiver.second,             {},
                               {user_kms}};
  return keying::krr_xml(redirect, static_cast<std::uint64_t>(std::time(nullptr)) + 2208988800ULL);
}

} // namespace mcx
