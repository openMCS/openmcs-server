//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Who has migrated (src/server/parts/migration.hpp), over a restart, and the service information of the migration
// requests (TS 24.379 clause 7A, annex F.1.2).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19).
#ifdef NDEBUG
#undef NDEBUG
#endif
#include "mcx/protocol.hpp"
#include "parts/migration.hpp"

#include <cassert>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <unistd.h>
using namespace mcx;

namespace {
const std::string alice = "sip:alice@a.test", visitor = "sip:visitor@b.test";

//------------------------------------------------------------------------------
// The marks and the permitted visitors survive a restart; a visitor who waits for the permission does not.
void restart(const std::string &path) {
  {
    MigrationRegistry registry;
    registry.open(path); // no file yet
    assert(!registry.mark_away(alice, {"b.test", visitor}));
    assert(!registry.authorized(alice, "c.test", visitor));
    assert(registry.authorized(alice, "b.test", visitor));
    registry.set_visitor("sip:guest@a.test", {"b.test", "sip:bob@b.test", true, true, 0});
    registry.set_visitor("sip:waiting@a.test", {"b.test", "sip:dave@b.test", false, false, 5});
  }
  MigrationRegistry registry;
  registry.open(path);
  assert(registry.away(alice) && registry.away(alice)->authorized && registry.away(alice)->partner_id == visitor);
  assert(registry.visitors() == 1 && registry.visitor("sip:guest@a.test")->permitted);
  assert(registry.visitor("sip:guest@a.test")->notified && !registry.visitor("sip:waiting@a.test"));
  // On to a third system: the earlier mark comes back, and the new one is not authorised yet.
  const auto before = registry.mark_away(alice, {"c.test", "sip:guest@c.test"});
  assert(before && before->partner == "b.test" && !registry.away(alice)->authorized);
  assert(registry.returned(alice)->partner == "c.test" && !registry.returned(alice));
  assert(registry.forget_visitor("sip:guest@a.test") && !registry.forget_visitor("sip:guest@a.test"));
  MigrationRegistry again;
  again.open(path);
  assert(again.away().empty() && again.visitors() == 0);
}

//------------------------------------------------------------------------------
// A file that cannot be read stops the server: it would not know who has migrated.
void unreadable(const std::string &path) {
  std::ofstream(path) << "{";
  bool refused = false;
  try {
    MigrationRegistry().open(path);
  } catch (const std::exception &) {
    refused = true;
  }
  assert(refused);
}

//------------------------------------------------------------------------------
// The elements of the request and of the response are read back as written, for each service.
void elements(const ServiceProfile &service, const std::string &boolean) {
  McpttInfo request;
  request.request_uri = alice;
  request.partner_mcvideo_id = visitor;
  request.service = {{"req-type", "migration-service-authorization-request"}, {"selected-user-profile-index", "2"}};
  auto read = parse_service_info(service_info_xml(request, service), service);
  assert(read.request_uri == alice && read.partner_mcvideo_id == visitor && read.service == request.service);
  McpttInfo response;
  response.request_uri = alice;
  response.partner_mcvideo_id = visitor;
  response.service = {{"resp-type", "migration-service-authorization-response"}, {"migration-auth-result", "false"}};
  const auto xml = service_info_xml(response, service);
  assert(xml.find("<" + boolean + ">false</" + boolean + ">") != std::string::npos);
  assert(parse_service_info(xml, service).service == response.service);
}

//------------------------------------------------------------------------------
// The service authorisation of a partner's user waits for the user's own system: only its permission lets it go on
// (clause 7A.3.5); "false", an error status and no answer refuse it.
void waiting(const std::function<void(Migration &, std::function<void(int)> &)> &answer, bool permitted) {
  Migration migration;
  std::function<void(int)> sent;
  std::vector<int> answers;
  Migration::Hooks hooks;
  hooks.partner_of = [](const std::string &id) { return id.ends_with("@a.test") ? std::string("a.test") : std::string(); };
  hooks.is_partner = [](const std::string &name) { return name == "a.test"; };
  hooks.send = [&](const std::string &, const MigrationMessage &, std::function<void(int)> done) { sent = std::move(done); };
  hooks.claims = [](const std::string &) {
    return std::optional<Json>(Json{{"token_type", "access"},
                                    {"sip_uri", "sip:visitor@b.test"},
                                    {"mcdata_id", "sip:visitor.mcdata@b.test"},
                                    {"primary_mcdata_id", "sip:alice.mcdata@a.test"}});
  };
  hooks.schedule = [](const std::function<void()> &task) { task(); };
  const auto status = [](int code) {
    SipResponse response;
    response.status_code = code;
    return response;
  };
  hooks.refusal = [&](const std::string &) { return status(403); };
  hooks.respond = [&](const std::string &, const SipResponse &response) { answers.push_back(response.status_code); };
  const auto claims = *hooks.claims("");
  migration.setup("b.test", "mcdata_id", std::move(hooks));
  assert(migration.registered("sip:visitor@b.test", "token", "sip:alice.mcdata@a.test", "1"));
  bool resumed = false;
  SipResponse response;
  assert(!migration.admits(claims, "transaction", response, [&](SipResponse &) { resumed = true; }) && response.deferred);
  answer(migration, sent);
  assert(answers.size() == 1 && answers.front() == (permitted ? 200 : 403) && resumed == permitted);
  assert(migration.admits(claims, "", response, {}) == permitted);
}

//------------------------------------------------------------------------------
// The answers of the user's own system.
void answers() {
  const auto said = [](bool yes) {
    return [yes](Migration &migration, std::function<void(int)> &) {
      const MigrationMessage message{MigrationMessage::response, "sip:alice.mcdata@a.test", "sip:visitor.mcdata@b.test",
                                     {}, yes};
      assert(migration.received(message, "a.test") == 200);
    };
  };
  waiting(said(true), true);
  waiting(said(false), false);
  waiting([](Migration &, std::function<void(int)> &sent) { sent(503); }, false);
  waiting([](Migration &migration, std::function<void(int)> &) { migration.tick(monotonic_ms() + 60000); }, false);
}
} // namespace

int main() {
  const auto path = (std::filesystem::temp_directory_path() / ("migration-" + std::to_string(::getpid()) + ".json")).string();
  restart(path);
  unreadable(path);
  std::filesystem::remove(path);
  elements(mcptt_service, "mcpttBoolean");
  elements(mcvideo_service, "mcvideoBoolean");
  answers();
  std::cout << "migration: ok\n";
}
