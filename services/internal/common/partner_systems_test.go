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

// ------------------------------------------------------------------------------
// TS 24.379 clause 9A.2.2.3.3: a functional alias may name users of a partner system, who activate it from there, but
// no unknown user of this system or of a system that is no partner. TS 24.281 clause 20.2.2.3: the same in MCVideo;
// TS 24.282 clause 22.2.2.3.3: in MCData.
func TestFunctionalAliasOfPartnerUsers(test *testing.T) {
	for user, valid := range map[string]bool{"sip:bob@b.test": true, "sip:bob@c.test": false, "sip:nobody@mcx.test": false} {
		cfg := testConfig()
		cfg.PartnerSystems = []PartnerSystem{{Domain: "b.test"}}
		cfg.FunctionalAliases = []FunctionalAlias{{ID: "sip:duty@mcx.test", Users: []string{user}, MaxSimultaneousActivations: 1}}
		if err := cfg.Validate(); (err == nil) != valid {
			test.Errorf("alias for %s: %v", user, err)
		}
		cfg.FunctionalAliases[0].Users, cfg.FunctionalAliases[0].MCVideoUsers = nil, []string{user}
		if err := cfg.Validate(); (err == nil) != valid {
			test.Errorf("MCVideo alias for %s: %v", user, err)
		}
		cfg.FunctionalAliases[0].MCVideoUsers, cfg.FunctionalAliases[0].MCDataUsers = nil, []string{user}
		if err := cfg.Validate(); (err == nil) != valid {
			test.Errorf("MCData alias for %s: %v", user, err)
		}
	}
}

// ------------------------------------------------------------------------------
// TS 23.280 clause 10.14: a partner's user may be an MCVideo member of a group, an unknown user may not.
func TestMCVideoGroupOfPartnerUsers(test *testing.T) {
	for user, valid := range map[string]bool{"sip:bob@b.test": true, "sip:bob@c.test": false, "sip:nobody@mcx.test": false} {
		cfg := testConfig()
		cfg.PartnerSystems = []PartnerSystem{{Domain: "b.test"}}
		cfg.Groups[0].MCVideo = &GroupMCVideo{Members: []string{user}}
		if err := cfg.Validate(); (err == nil) != valid {
			test.Errorf("MCVideo member %s: %v", user, err)
		}
	}
}

// ------------------------------------------------------------------------------
// TS 24.282 clause 11.1: a partner's user may be an MCData member of a group and be named in a user's one-to-one lists,
// an unknown user may not.
func TestMCDataOfPartnerUsers(test *testing.T) {
	for user, valid := range map[string]bool{"sip:bob@b.test": true, "sip:bob@c.test": false, "sip:nobody@mcx.test": false} {
		cfg := testConfig()
		cfg.PartnerSystems = []PartnerSystem{{Domain: "b.test"}}
		cfg.Groups[0].MCData = &GroupMCData{Members: []string{user}}
		if err := cfg.Validate(); (err == nil) != valid {
			test.Errorf("MCData member %s: %v", user, err)
		}
		cfg.Groups[0].MCData = nil
		cfg.Users[0].MCDataID = "sip:alice.data@mcx.test"
		for _, rights := range []*MCDataPolicy{{Targets: []string{user}}, {IncomingFrom: []string{user}}} {
			cfg.Users[0].MCData = rights
			if err := cfg.Validate(); (err == nil) != valid {
				test.Errorf("MCData one-to-one entry %s: %v", user, err)
			}
		}
	}
}
