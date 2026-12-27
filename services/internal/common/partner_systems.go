//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems this system is interconnected with (TS 23.280 clause 10.14): their users may be called and
// may be members of this system's groups, by an identity of the partner's domain.
//
// Specifications: TS 23.280 V19.10.1 (Rel-19), TS 24.481 V19.3.0 (Rel-19).
package common

import (
	"errors"
	"fmt"
	"net/url"
	"strings"
)

// ------------------------------------------------------------------------------
// PartnerSystem is one partner MC system of the configuration ("partner_systems").
type PartnerSystem struct {
	// The domain of the MC service IDs and group IDs of the partner system.
	Domain string `json:"domain"`
	// TS 24.481 clause 6.2.5.2, the group ID routing database, for the group IDs of that domain: the partner GMS's
	// HTTPS address, under which its XCAP root is; empty: no groups are shared with the partner.
	GMS string `json:"gms,omitempty"`
	// Clauses 6.2.5.1 and 6.2.5.2: the public service identity for accessing documents of the partner's GMS, an entry
	// of this GMS's authorized GMS list.
	GMSServiceURI string `json:"gms_service_uri,omitempty"`
	// The secret both GMSs authenticate with (HTTP Basic, the user name being the sender's domain): the partner's
	// X-3GPP-Asserted-Identity is trusted with it only.
	Secret string `json:"secret,omitempty"`
	// The CAs of the partner GMS's certificate (a PEM file); this system's CA when empty.
	CAFile string `json:"ca_file,omitempty"`
	// TS 33.180 clause 11.1.2.2: the KMS of the partner's GMS, whose certificate this system's KMS serves
	// (security.external_kms_certificates). Empty: no group keys are exchanged.
	KMS string `json:"kms,omitempty"`
}

// ------------------------------------------------------------------------------
// The URI a partner's GMS is keyed as (TS 33.180 clause 5.7), as gmsIdentity for this one.
func (partner PartnerSystem) gmsIdentity() string {
	return strings.TrimRight(partner.GMS, "/") + "/xcap-root/org.openmobilealliance.groups"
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
	if proxy, err := url.Parse(cfg.PartnerProxy); cfg.PartnerProxy != "" &&
		(err != nil || proxy.Scheme != "https" || proxy.Host == "" || proxy.Path != "" || cfg.ServerSecret == "") {
		return errors.New("partner_proxy is an https origin, used with the server credentials")
	}
	seen := map[string]bool{strings.ToLower(cfg.Domain): true}
	for _, partner := range cfg.PartnerSystems {
		domain := strings.ToLower(partner.Domain)
		if domain == "" || strings.ContainsAny(domain, "@:;<> ") || seen[domain] {
			return fmt.Errorf("partner_systems: invalid, repeated or own domain %q", partner.Domain)
		}
		seen[domain] = true
		if partner.GMS == "" {
			continue
		}
		if !strings.HasPrefix(partner.GMS, "https://") || partner.gmsIdentity() == cfg.gmsIdentity() {
			return fmt.Errorf("partner system %q: the GMS needs an https address other than this system's", domain)
		}
		if cfg.GMSServiceURI == "" || !validSIPIdentity(partner.GMSServiceURI) || partner.GMSServiceURI == cfg.GMSServiceURI {
			return fmt.Errorf("partner system %q: gms_service_uri is required, of this system and of the partner", domain)
		}
		if len(partner.Secret) < 16 {
			return fmt.Errorf("partner system %q: a secret of 16 characters or more is required", domain)
		}
		if partner.KMS != "" && (!strings.HasPrefix(partner.KMS, "https://") || partner.KMS == cfg.Endpoints.KMS) {
			return fmt.Errorf("partner system %q: the KMS needs an https address other than this system's", domain)
		}
	}
	return nil
}
