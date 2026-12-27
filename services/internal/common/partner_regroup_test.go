//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Temporary groups of groups of two systems: two GMSs on local HTTPS servers (partner_regroup.go).
//
// Specifications: TS 24.481 V19.3.0 (Rel-19) clauses 6.3.14.3 and 6.3.15.3.
package common

import (
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"
	"time"
)

// ------------------------------------------------------------------------------
// Helper: the GMSs of a.test and b.test with all routes, partners of each other; b.test gives a.test this mutual aid.
func regroupTestGMSs(t *testing.T, mutualAid string) (home, away *service, awayServer *httptest.Server) {
	t.Helper()
	servers := map[*service]*httptest.Server{}
	gms := func(domain string) *service {
		svc, plain := partnerTestGMS(t, domain)
		plain.Close()
		mux := http.NewServeMux()
		svc.routesGMS(mux)
		svc.routesGroupDocuments(mux)
		server := httptest.NewTLSServer(mux)
		t.Cleanup(server.Close)
		svc.cfg.Endpoints.GMS = server.URL
		servers[svc] = server
		return svc
	}
	home, away = gms("a.test"), gms("b.test")
	interconnectGMS(home, away, servers[away])
	interconnectGMS(away, home, servers[home])
	away.cfg.PartnerSystems[0].MutualAid = mutualAid
	return home, away, servers[away]
}

// ------------------------------------------------------------------------------
// TS 24.481 clauses 6.3.14.3.2 and 6.3.15.3.2: the partner's GMS checks, marks and frees its constituent group, once at
// a time, and only as its mutual aid allows; a refused step leaves no mark.
func TestPartnerRegroupSteps(t *testing.T) {
	priority := uint8(3)
	mark := &TemporaryRegroup{TGI: "sip:temp@a.test", Requestor: "sip:alice@a.test", GroupPriority: &priority,
		Constituents: []string{sharedGroup, "sip:private@b.test", "sip:shared@b.test"}}
	for _, item := range []struct {
		aid, group string
		status     int
	}{
		{"groups", "sip:private@b.test", http.StatusOK},
		{"trusted", "sip:shared@b.test", http.StatusOK},
		{"trusted", "sip:private@b.test", http.StatusForbidden},
		{"none", "sip:shared@b.test", http.StatusForbidden},
		{"", "sip:shared@b.test", http.StatusForbidden},
		{"groups", "sip:unknown@b.test", http.StatusForbidden},
	} {
		home, away, _ := regroupTestGMSs(t, item.aid)
		for _, kind := range []string{"check", "notification"} {
			if got := home.regroupStep(kind, item.group, mark); got != item.status {
				t.Errorf("%s of %s with %q: %d", kind, item.group, item.aid, got)
			}
		}
		group, _ := away.group(item.group)
		if item.status != http.StatusOK {
			if group.RegroupedBy != nil {
				t.Errorf("%+v: marked", item)
			}
			continue
		}
		if !sameRegroupMark(group.RegroupedBy, mark) {
			t.Errorf("the mark: %+v", group.RegroupedBy)
		}
		other := *mark
		other.TGI = "sip:other@a.test"
		if got := home.regroupStep("check", item.group, &other); got != http.StatusForbidden {
			t.Errorf("a second temporary group: %d", got)
		}
		home.regroupStep("delete", item.group, &other)
		if group, _ := away.group(item.group); group.RegroupedBy == nil {
			t.Error("another temporary group's removal frees the group")
		}
		if got := home.regroupStep("delete", item.group, mark); got != http.StatusOK {
			t.Errorf("the removal: %d", got)
		}
		if group, _ := away.group(item.group); group.RegroupedBy != nil {
			t.Error("the group stays regrouped")
		}
	}
}

// ------------------------------------------------------------------------------
// TS 24.481 clause 6.3.14.3.2 step a: a temporary group or a requestor of another system, or a request that is not a
// partner's, is refused; without an answer the step fails.
func TestPartnerRegroupRefusals(t *testing.T) {
	home, _, server := regroupTestGMSs(t, "groups")
	constituents := []string{"sip:private@b.test"}
	for _, mark := range []*TemporaryRegroup{
		{TGI: "sip:temp@b.test", Requestor: "sip:alice@a.test", Constituents: constituents},
		{TGI: "sip:temp@c.test", Requestor: "sip:alice@a.test", Constituents: constituents},
		{TGI: "sip:temp@a.test", Requestor: "sip:bob@b.test", Constituents: constituents},
		{TGI: "sip:temp@a.test", Requestor: "sip:alice@a.test", Constituents: []string{"sip:shared@b.test"}},
	} {
		if got := home.regroupStep("notification", "sip:private@b.test", mark); got != http.StatusForbidden {
			t.Errorf("%+v: %d", mark, got)
		}
	}
	mark := &TemporaryRegroup{TGI: "sip:temp@a.test", Requestor: "sip:alice@a.test", Constituents: constituents}
	home.cfg.PartnerSystems[0].Secret = "another"
	if got := home.regroupStep("check", "sip:private@b.test", mark); got != http.StatusForbidden {
		t.Errorf("wrong credentials: %d", got)
	}
	if got := home.regroupStep("delete", "sip:private@b.test", mark); got/100 == 2 {
		t.Errorf("a removal with wrong credentials: %d", got)
	}
	server.Close()
	if got := home.regroupStep("check", "sip:private@b.test", mark); got != http.StatusGatewayTimeout {
		t.Errorf("without an answer: %d", got)
	}
}

// ------------------------------------------------------------------------------
// The partner reads the temporary group its group is part of, and nobody else's; a mark whose temporary group is gone
// is removed.
func TestPartnerTemporaryGroup(t *testing.T) {
	home, away, _ := regroupTestGMSs(t, "groups")
	clock := time.Now()
	away.now = func() time.Time { return clock }
	temporary := Group{ID: "sip:temp@a.test", TemporaryConstituents: []string{"sip:private@a.test", "sip:private@b.test"}, ProtectMedia: true}
	home.cfg.Groups = append(home.cfg.Groups, temporary,
		Group{ID: "sip:own@a.test", TemporaryConstituents: []string{"sip:private@a.test"}})
	if got := home.regroupStep("notification", "sip:private@b.test", regroupMark(temporary, "sip:alice@a.test")); got != http.StatusOK {
		t.Fatalf("notification: %d", got)
	}
	group, ok := away.group(temporary.ID)
	if !ok || !slices.Equal(group.TemporaryConstituents, temporary.TemporaryConstituents) || !group.ProtectMedia {
		t.Fatalf("the partner's copy: %v %+v", ok, group)
	}
	if keyed := away.keyGroup(group); !slices.Equal(keyed.Members, []string{"sip:x@b.test"}) {
		t.Errorf("the members the partner gives the key to: %v", keyed.Members)
	}
	if _, ok := away.group("sip:own@a.test"); ok {
		t.Error("a temporary group without a group of the partner is given to it")
	}
	marked := func() bool { group, _ := away.group("sip:private@b.test"); return group.RegroupedBy != nil }
	supervised := func() bool {
		away.supervisePartnerMark("sip:private@b.test", temporary.ID)
		for range 40 {
			if !marked() {
				return false
			}
			time.Sleep(5 * time.Millisecond)
		}
		return true
	}
	clock = clock.Add(partnerFormationTime)
	if !supervised() {
		t.Error("the mark of an existing temporary group is removed")
	}
	home.cfg.Groups = home.cfg.Groups[:2]
	if !supervised() {
		t.Error("the mark is confirmed before its time")
	}
	clock = clock.Add(partnerMarkInterval)
	if supervised() {
		t.Error("the mark of a temporary group that is gone stays")
	}
}

// ------------------------------------------------------------------------------
// The node selector of clause 6.3.14.3.1.
func TestRegroupedSelector(t *testing.T) {
	for selector, want := range map[string]string{
		`group/list-service/x:on-network-regrouped[@temporary-MCPTT-group-ID="sip:t@a.test"]`: "sip:t@a.test",
		`group/list-service/on-network-regrouped[@temporary-MCPTT-group-ID='sip:t@a.test']`:   "sip:t@a.test",
		`group/list-service`: "",
		`group/list-service/list/entry[@uri="sip:t@a.test"]`: "",
	} {
		if got := regroupedSelectorTGI(selector); got != want {
			t.Errorf("%s: %q", selector, got)
		}
	}
}
