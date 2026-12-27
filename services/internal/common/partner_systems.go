//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems this system is interconnected with (TS 23.280 clause 10.14): their users may be called and
// may be members of this system's groups, by an identity of the partner's domain.
//
// Specifications: TS 23.280 V19.10.1 (Rel-19), TS 24.481 V19.3.0 (Rel-19).
package common

import (
	"fmt"
	"strings"
)

// ------------------------------------------------------------------------------
// PartnerSystem is one partner MC system of the configuration ("partner_systems").
type PartnerSystem struct {
	// The domain of the MC service IDs and group IDs of the partner system.
	Domain string `json:"domain"`
}

// ------------------------------------------------------------------------------
// Helper: the partner system an MC service ID or group ID belongs to by its domain; nil for none.
func (cfg Config) partnerOf(id string) *PartnerSystem {
	if !validSIPIdentity(id) {
		return nil
	}
	domain := uriDomain(id)
	for index := range cfg.PartnerSystems {
		if strings.EqualFold(cfg.PartnerSystems[index].Domain, domain) {
			return &cfg.PartnerSystems[index]
		}
	}
	return nil
}

// ------------------------------------------------------------------------------
// Helper: checks the partner systems: each has a domain of its own, other than this system's.
func (cfg Config) validatePartnerSystems() error {
	seen := map[string]bool{strings.ToLower(cfg.Domain): true}
	for _, partner := range cfg.PartnerSystems {
		domain := strings.ToLower(partner.Domain)
		if domain == "" || strings.ContainsAny(domain, "@:;<> ") || seen[domain] {
			return fmt.Errorf("partner_systems: invalid, repeated or own domain %q", partner.Domain)
		}
		seen[domain] = true
	}
	return nil
}
