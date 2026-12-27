//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// openmcx-mcptt-gateway: the entry point of the MCPTT gateway server (class Gateway, gateway.hpp).
//
// Specifications: TS 24.379 V19.7.0 (Rel-19).

#include "gateway.hpp"

#include "parts/program.hpp"

//------------------------------------------------------------------------------
// Helper: the process entry point; runs the gateway through the servers' shared entry point (serve).
int main(int argc, char **argv) {
  return mcx::serve(argc, argv, "openmcx-mcptt-gateway",
                    [](mcx::Json cfg, bool disable_tls) { mcx::gateway::Gateway(std::move(cfg), disable_tls).run(); });
}
