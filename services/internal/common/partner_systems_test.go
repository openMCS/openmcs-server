//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The partner MC systems of the configuration (partner_systems.go).
//
// Specifications: TS 23.280 V19.10.1 (Rel-19).
package common

import "testing"

// ------------------------------------------------------------------------------
// TS 23.280 clause 10.14: an identity belongs to the partner system with its domain; the domains are distinct.
func TestPartnerSystems(t *testing.T) {
	cfg := Config{Domain: "a.test", PartnerSystems: []PartnerSystem{{Domain: "B.test"}}}
	if err := cfg.validatePartnerSystems(); err != nil {
		t.Fatal(err)
	}
	if cfg.partnerOf("sip:bob@b.test") == nil {
		t.Error("a user of the partner's domain is not taken as one")
	}
	for _, id := range []string{"sip:alice@a.test", "sip:bob@x.b.test", "bob@b.test", "sip:b.test", ""} {
		if cfg.partnerOf(id) != nil {
			t.Errorf("%q is taken as a partner's user", id)
		}
	}
	for _, domain := range []string{"", "a.test", "b.TEST", "x@y"} {
		bad := Config{Domain: "a.test", PartnerSystems: []PartnerSystem{{Domain: "b.test"}, {Domain: domain}}}
		if bad.validatePartnerSystems() == nil {
			t.Errorf("the partner domain %q is accepted", domain)
		}
	}
}
