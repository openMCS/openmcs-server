//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems this system is interconnected with (TS 23.280 clause 10.14): their users may be called and
// may be members of this system's groups, by an identity of the partner's domain.
//
// Specifications: TS 23.280 V19.10.1 (Rel-19), TS 24.481 V19.3.0 (Rel-19).
package common

import (
	"crypto/rsa"
	"errors"
	"fmt"
	"net/url"
	"slices"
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
	// The partner's MCData content server (partner_files.go), its HTTPS address; empty: no files are exchanged.
	ContentServer string `json:"content_server,omitempty"`
	// The secret both GMSs, and both content servers, authenticate with (HTTP Basic, the user name being the sender's
	// domain): the partner's X-3GPP-Asserted-Identity is trusted with it only.
	Secret string `json:"secret,omitempty"`
	// The CAs of the partner GMS's certificate (a PEM file); this system's CA when empty.
	CAFile string `json:"ca_file,omitempty"`
	// TS 33.180 clause 11.1.2.2: the KMS of the partner's GMS, whose certificate this system's KMS serves
	// (security.external_kms_certificates). Empty: no group keys are exchanged.
	KMS string `json:"kms,omitempty"`
	// The mutual aid relationship of TS 24.379 clauses 10.1.1.5.2.2 and 10.1.1.5.2.3, as mutual_aid of the MCPTT
	// server: whether the partner's GMS may combine a group of this system into a temporary group (TS 24.481 clause
	// 6.3.14.3.2). "none" (or empty): no; "groups": yes; "trusted": a group with members of the partner only.
	MutualAid string `json:"mutual_aid,omitempty"`

	// Migration (TS 33.180 clause 5.1.4.2): the issuer of the partner's IdMS, its token endpoint being "/token" under
	// it, and the PEM file of the public key it signs with, provisioned out of band. Without the key no user of the
	// partner signs in here; without the issuer no user of this system does there.
	Issuer      string `json:"issuer,omitempty"`
	IDMSKeyFile string `json:"idms_key_file,omitempty"`
	idmsKey     *rsa.PublicKey
	// The rest of the partner's MCS UE initial configuration, given to the users who may migrate there (TS 24.484
	// clause 8.3.2.1 item 10 g xii): as the values of the same names of this configuration.
	OAuthClientID  string               `json:"oauth_client_id,omitempty"`
	ServiceURI     string               `json:"service_uri,omitempty"`
	MCVideoService MCVideoServiceConfig `json:"mcvideo_service,omitzero"`
	MCDataService  MCDataServiceConfig  `json:"mcdata_service,omitzero"`
	Endpoints      Endpoints            `json:"endpoints,omitzero"`
	UEInitConfig   *UEInitConfig        `json:"ue_init_config,omitempty"`
}

// ------------------------------------------------------------------------------
// TS 24.484 clause 8.3.2.7: the identity of a partner MCPTT system in <PartnerMCPTTSystemId>, a URI of its domain.
func partnerSystemID(domain string) string { return "sip:" + strings.ToLower(domain) }

// ------------------------------------------------------------------------------
// Helper: the domain of such an identity.
func partnerSystemDomain(id string) string {
	id = strings.TrimSpace(id)
	return strings.ToLower(id[strings.Index(id, ":")+1:])
}

// ------------------------------------------------------------------------------
// Helper: the partner system of a domain; nil for none.
func (cfg Config) partnerByDomain(domain string) *PartnerSystem {
	for index := range cfg.PartnerSystems {
		if strings.EqualFold(cfg.PartnerSystems[index].Domain, domain) {
			return &cfg.PartnerSystems[index]
		}
	}
	return nil
}

// ------------------------------------------------------------------------------
// TS 24.484 clause 8.3.2.1 item 10 g xii: the <MigratablePartnerMCPTTSystemInfo> of a user: each system with its MCS UE
// initial configuration, for any UE.
func (cfg Config) migratablePartners(user User) []migratablePartnerXML {
	var out []migratablePartnerXML
	for _, domain := range user.MigrateTo {
		partner := cfg.partnerByDomain(domain)
		if partner == nil {
			continue // refused by validateMigration
		}
		there := Config{Domain: partner.Domain, Issuer: partner.Issuer, OAuthClientID: partner.OAuthClientID,
			ServiceURI: partner.ServiceURI, MCVideoService: partner.MCVideoService, MCDataService: partner.MCDataService,
			Endpoints: partner.Endpoints, UEInitConfig: partner.UEInitConfig}
		out = append(out, migratablePartnerXML{SystemID: partnerSystemID(partner.Domain), UE: there.ueInitConfigXML()})
	}
	return out
}

// ------------------------------------------------------------------------------
// TS 24.484 clause 9.3.2.1: the partner systems a user may migrate to with MCVideo, by domain: those of migrate_to that
// have an MCVideo server.
func (cfg Config) mcvideoMigrateTo(user User) []string {
	var out []string
	for _, domain := range user.MigrateTo {
		if partner := cfg.partnerByDomain(domain); user.MCVideoID != "" && partner != nil && partner.MCVideoService.ServiceURI != "" {
			out = append(out, domain)
		}
	}
	return out
}

// ------------------------------------------------------------------------------
// TS 24.484 clause 9.3.2.1: the <MigratablePartnerMCVideoSystemInfo> of a user, as migratablePartners.
func (cfg Config) mcvideoMigratablePartners(user User) []mcvideoMigratablePartnerXML {
	user.MigrateTo = cfg.mcvideoMigrateTo(user)
	var out []mcvideoMigratablePartnerXML
	for _, partner := range cfg.migratablePartners(user) {
		out = append(out, mcvideoMigratablePartnerXML(partner))
	}
	return out
}

// ------------------------------------------------------------------------------
// TS 24.484 clause 10.3.2.1 item 9 i vi: the partner systems a user may migrate to with MCData, by domain: those of
// migrate_to that have an MCData server.
func (cfg Config) mcdataMigrateTo(user User) []string {
	var out []string
	for _, domain := range user.MigrateTo {
		if partner := cfg.partnerByDomain(domain); user.MCDataID != "" && partner != nil && partner.MCDataService.ServiceURI != "" {
			out = append(out, domain)
		}
	}
	return out
}

// ------------------------------------------------------------------------------
// TS 24.484 clause 10.3.2.1 item 9 i vi: the <MigratablePartnerMCDataSystemInfo> of a user, as migratablePartners.
func (cfg Config) mcdataMigratablePartners(user User) []mcdataMigratablePartnerXML {
	user.MigrateTo = cfg.mcdataMigrateTo(user)
	var out []mcdataMigratablePartnerXML
	for _, partner := range cfg.migratablePartners(user) {
		out = append(out, mcdataMigratablePartnerXML(partner))
	}
	return out
}

// ------------------------------------------------------------------------------
// Helper: checks what a user has to do with migration.
func (cfg Config) validateMigration(user User) error {
	for _, domain := range user.MigrateTo {
		partner := cfg.partnerByDomain(domain)
		if partner == nil || partner.Issuer == "" || partner.OAuthClientID == "" || partner.ServiceURI == "" ||
			partner.Endpoints.CMS == "" || partner.Endpoints.GMS == "" || partner.Endpoints.KMS == "" {
			return fmt.Errorf("user %q may migrate to %q, which is no partner system with issuer, oauth_client_id, "+
				"service_uri and the endpoints cms, gms and kms", user.MCPTTID, domain)
		}
	}
	if user.PrimaryMCPTTID == "" {
		if user.PrimaryMCVideoID != "" || user.PrimaryMCDataID != "" {
			return fmt.Errorf("user %q: primary_mcvideo_id or primary_mcdata_id without primary_mcptt_id", user.MCPTTID)
		}
		return nil
	}
	partner := cfg.partnerOf(user.PrimaryMCPTTID)
	if partner == nil || partner.IDMSKeyFile == "" {
		return fmt.Errorf("user %q: primary_mcptt_id needs a partner system with an idms_key_file", user.MCPTTID)
	}
	if user.PrimaryMCVideoID != "" && (user.MCVideoID == "" || cfg.partnerOf(user.PrimaryMCVideoID) != partner) {
		return fmt.Errorf("user %q: primary_mcvideo_id needs an mcvideo_id, and the domain of primary_mcptt_id", user.MCPTTID)
	}
	if user.PrimaryMCDataID != "" && (user.MCDataID == "" || cfg.partnerOf(user.PrimaryMCDataID) != partner) {
		return fmt.Errorf("user %q: primary_mcdata_id needs an mcdata_id, and the domain of primary_mcptt_id", user.MCPTTID)
	}
	for _, other := range cfg.Users {
		if other.PrimaryMCPTTID == user.PrimaryMCPTTID && other.MCPTTID != user.MCPTTID {
			return fmt.Errorf("two accounts for %q", user.PrimaryMCPTTID)
		}
		if user.PrimaryMCVideoID != "" && other.PrimaryMCVideoID == user.PrimaryMCVideoID && other.MCPTTID != user.MCPTTID {
			return fmt.Errorf("two accounts for %q", user.PrimaryMCVideoID)
		}
		if user.PrimaryMCDataID != "" && other.PrimaryMCDataID == user.PrimaryMCDataID && other.MCPTTID != user.MCPTTID {
			return fmt.Errorf("two accounts for %q", user.PrimaryMCDataID)
		}
	}
	return nil
}

// ------------------------------------------------------------------------------
// Helper: reads the keys of the partners' IdMSs; only the IdMS needs them.
func (cfg *Config) loadPartnerKeys() error {
	cfg.PartnerSystems = slices.Clone(cfg.PartnerSystems)
	for index := range cfg.PartnerSystems {
		partner := &cfg.PartnerSystems[index]
		if partner.IDMSKeyFile == "" {
			continue
		}
		key, err := LoadRSAPublicKey(partner.IDMSKeyFile)
		if err != nil {
			return fmt.Errorf("partner system %q: idms_key_file: %w", partner.Domain, err)
		}
		partner.idmsKey = key
	}
	return nil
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
		if !slices.Contains([]string{"", "none", "groups", "trusted"}, partner.MutualAid) {
			return fmt.Errorf("partner system %q: mutual_aid is none, groups or trusted", domain)
		}
		if (partner.Issuer != "" && (!strings.HasPrefix(partner.Issuer, "https://") || partner.Issuer == cfg.Issuer)) ||
			(partner.IDMSKeyFile != "" && partner.Issuer == "") {
			return fmt.Errorf("partner system %q: the IdMS needs an https issuer other than this system's", domain)
		}
		if err := partner.UEInitConfig.validate(); err != nil {
			return fmt.Errorf("partner system %q: %w", domain, err)
		}
		if partner.ContentServer != "" && (!strings.HasPrefix(partner.ContentServer, "https://") || len(partner.Secret) < 16) {
			return fmt.Errorf("partner system %q: the content server needs an https address and a secret of 16 characters or more", domain)
		}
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
