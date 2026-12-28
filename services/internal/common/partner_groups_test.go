//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Groups shared between two systems: two GMSs on local HTTPS servers (partner_groups.go).
//
// Specifications: TS 24.481 V19.3.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19), TS 33.180 V19.4.0 (Rel-19).
package common

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"slices"
	"strings"
	"testing"
	"time"
)

const (
	sharedGroup  = "sip:shared@a.test"
	partnerProof = "0123456789abcdef"
)

// ------------------------------------------------------------------------------
// Helper: the GMS of a domain with one group shared@<domain> of alice@a.test and bob@b.test, over HTTPS.
func partnerTestGMS(t *testing.T, domain string) (*service, *httptest.Server) {
	t.Helper()
	svc := &service{ctx: context.Background(), role: RoleGMS, dataDir: t.TempDir(), now: time.Now}
	svc.cfg.Domain, svc.cfg.GMSServiceURI = domain, "sip:gms@"+domain
	svc.cfg.Groups = []Group{
		{ID: "sip:shared@" + domain, Members: []string{"sip:alice@a.test", "sip:bob@b.test"}, ProtectMedia: true,
			PriorityPolicy: map[string]interface{}{"emergency_users": []any{"sip:alice@a.test", "sip:bob@b.test"}}},
		{ID: "sip:private@" + domain, Members: []string{"sip:x@" + domain}}}
	if err := svc.loadGroupStore(); err != nil {
		t.Fatal(err)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET "+groupsAUID+"/global/byGroupID/{group}", func(writer http.ResponseWriter, request *http.Request) {
		svc.serveGroupDocument(writer, request, request.PathValue("group"), true)
	})
	server := httptest.NewTLSServer(mux)
	t.Cleanup(server.Close)
	svc.cfg.Endpoints.GMS = server.URL
	return svc, server
}

// ------------------------------------------------------------------------------
// Helper: makes two GMSs partners of each other.
func interconnectGMS(from, to *service, server *httptest.Server) {
	from.cfg.PartnerSystems = []PartnerSystem{{Domain: to.cfg.Domain, GMS: server.URL, GMSServiceURI: to.cfg.GMSServiceURI,
		Secret: partnerProof, KMS: "https://kms." + to.cfg.Domain}}
	from.partnerDocs.client = map[string]*http.Client{to.cfg.Domain: server.Client()}
}

// ------------------------------------------------------------------------------
// TS 23.280 clause 10.2.7.3: a partner's group is fetched with this system's members only, stored, confirmed by its
// entity tag, changed when the home GMS changes it, kept while that GMS is away, and removed with it.
func TestPartnerGroupDocument(t *testing.T) {
	home, homeServer := partnerTestGMS(t, "a.test")
	away, awayServer := partnerTestGMS(t, "b.test")
	interconnectGMS(home, away, awayServer)
	interconnectGMS(away, home, homeServer)
	clock := time.Now()
	away.now = func() time.Time { return clock }

	group, ok := away.group(sharedGroup)
	if !ok || !slices.Equal(group.Members, []string{"sip:bob@b.test"}) || !group.ProtectMedia {
		t.Fatalf("the partner's copy: %v %+v", ok, group)
	}
	if doc, ok := away.documentOf(sharedGroup); !ok || strings.Contains(string(doc.XML), "alice") {
		t.Error("the partner's copy names a member of the home system")
	}
	if _, ok := away.group("sip:private@a.test"); ok {
		t.Error("a group without members of the partner is given to it")
	}

	home.cfg.Groups[0].Members = append(home.cfg.Groups[0].Members, "sip:dave@b.test")
	if group, _ := away.group(sharedGroup); len(group.Members) != 1 {
		t.Error("a fresh copy is asked for again")
	}
	clock = clock.Add(partnerFreshness)
	if group, _ := away.group(sharedGroup); !slices.Contains(group.Members, "sip:dave@b.test") {
		t.Error("a change at the home GMS is not taken over")
	}

	homeServer.Close()
	clock = clock.Add(partnerFreshness)
	if _, ok := away.group(sharedGroup); !ok {
		t.Error("the stored copy does not serve while the home GMS is away")
	}
	restarted := &service{ctx: away.ctx, role: RoleGMS, cfg: away.cfg, dataDir: away.dataDir, now: away.now}
	restarted.partnerDocs.client = away.partnerDocs.client
	if _, ok := restarted.group(sharedGroup); !ok {
		t.Error("the stored copy does not survive a restart")
	}
}

// ------------------------------------------------------------------------------
// TS 24.481 clause 6.2.5.1: only a GMS of the authorized GMS list, with its credentials, is a partner's.
func TestPartnerGMSAuthorization(t *testing.T) {
	home, _ := partnerTestGMS(t, "a.test")
	away, awayServer := partnerTestGMS(t, "b.test")
	interconnectGMS(home, away, awayServer)
	for _, item := range []struct {
		identity, user, secret string
		partner                bool
	}{
		{"sip:gms@b.test", "b.test", partnerProof, true},
		{"sip:gms@c.test", "b.test", partnerProof, false},
		{"sip:gms@b.test", "c.test", partnerProof, false},
		{"sip:gms@b.test", "b.test", "wrong", false},
		{"sip:gms@b.test", "b.test", "", false},
	} {
		request := httptest.NewRequest(http.MethodGet, "/", nil)
		request.Header.Set(assertedIdentityHeader, `"`+item.identity+`"`)
		request.SetBasicAuth(item.user, item.secret)
		if got := home.partnerGMS(request) != nil; got != item.partner {
			t.Errorf("%+v: partner %v", item, got)
		}
	}
}

// ------------------------------------------------------------------------------
// TS 33.180 clause 11.1.2.2: the key of a partner's group is taken as its GMS gives it, kept while unchanged or while
// that GMS is away, and dropped when that GMS refuses it.
func TestPartnerGroupKey(t *testing.T) {
	away, _ := partnerTestGMS(t, "b.test")
	id, status := uint32(7), http.StatusOK
	mux := http.NewServeMux()
	mux.HandleFunc("GET /internal/gktp", func(writer http.ResponseWriter, request *http.Request) {
		if request.URL.Query().Get("user_id") != away.cfg.gmsIdentity() || request.URL.Query().Get("group_id") != sharedGroup {
			t.Errorf("asked for %s", request.URL.RawQuery)
		}
		if status == http.StatusOK && request.URL.Query().Get("known_document_id") == "7" && id == 7 {
			writer.WriteHeader(http.StatusNotModified)
			return
		}
		writeJSON(writer, status, map[string]any{"document": "gktp"})
	})
	server := httptest.NewTLSServer(mux)
	defer server.Close()
	away.cfg.PartnerSystems = []PartnerSystem{{Domain: "a.test", GMS: server.URL, GMSServiceURI: "sip:gms@a.test",
		Secret: partnerProof, KMS: "https://kms.a.test"}}
	away.partnerDocs.client = map[string]*http.Client{"a.test": server.Client()}
	opened := 0
	away.keyTool = func(request map[string]any) (json.RawMessage, error) {
		opened++
		if request["op"] != "gktp-open" || request["sender_kms_uri"] != "https://kms.a.test" {
			return nil, errors.New("unexpected key tool request")
		}
		return json.Marshal(map[string]any{"key": strings.Repeat("01", 16), "random": strings.Repeat("02", 16), "id": id,
			"valid_from": 1000, "valid_to": 5000})
	}
	keys := testKeyServer(t, nil)
	defer keys.Close()
	away.cfg.Endpoints = Endpoints{GMS: "https://gms.example.org", KMS: keys.URL}
	away.cfg.Issuer, away.cfg.KeyClients = keys.URL, []KeyClient{testGMSKeyClient}
	kms := func() (*http.Client, error) { return keys.Client(), nil }
	key := func() (groupKeyRecord, error) {
		return away.partnerGroupKey(context.Background(), &away.cfg.PartnerSystems[0], sharedGroup, 2000, kms)
	}
	for range 2 {
		if record, err := key(); err != nil || record.ID != 7 {
			t.Fatalf("%+v %v", record, err)
		}
	}
	if opened != 1 {
		t.Errorf("an unchanged key was opened %d times", opened)
	}
	id = 8
	if record, err := key(); err != nil || record.ID != 8 {
		t.Errorf("the new key: %+v %v", record, err)
	}
	status = http.StatusInternalServerError
	if record, err := key(); err != nil || record.ID != 8 {
		t.Errorf("the held key while the partner fails: %+v %v", record, err)
	}
	status = http.StatusForbidden
	if _, err := key(); !errors.Is(err, errPartnerKeyRefused) {
		t.Errorf("a refused key: %v", err)
	}
}

// ------------------------------------------------------------------------------
// TS 33.180 clause 5.7.2: a member of this system who has just left a partner's group does not get its new key from a
// member list still held as fresh; without a list as recent as the key nobody gets it.
func TestPartnerGroupKeyAfterMemberLeft(t *testing.T) {
	home, _ := partnerTestGMS(t, "a.test")
	away, _ := partnerTestGMS(t, "b.test")
	id, listed := uint32(7), true
	mux := http.NewServeMux()
	mux.HandleFunc("GET /internal/gktp", func(writer http.ResponseWriter, _ *http.Request) {
		writeJSON(writer, http.StatusOK, map[string]any{"document": "gktp"})
	})
	mux.HandleFunc("GET "+groupsAUID+"/global/byGroupID/{group}", func(writer http.ResponseWriter, request *http.Request) {
		if !listed {
			writer.WriteHeader(http.StatusBadGateway)
			return
		}
		home.serveGroupDocument(writer, request, request.PathValue("group"), true)
	})
	server := httptest.NewTLSServer(mux)
	defer server.Close()
	interconnectGMS(home, away, server)
	interconnectGMS(away, home, server)
	keys := testKeyServer(t, nil)
	defer keys.Close()
	away.cfg.Endpoints = Endpoints{GMS: "https://gms.example.org", KMS: keys.URL}
	away.cfg.Issuer, away.cfg.KeyClients = keys.URL, []KeyClient{testGMSKeyClient}
	away.cfg.ServerClientID, away.cfg.ServerSecret, away.cfg.ServiceURI = "server", "secret", "sip:mcptt@b.test"
	away.cfg.Users = []User{{MCPTTID: "sip:bob@b.test"}, {MCPTTID: "sip:dave@b.test"}}
	clock := time.Unix(2000, 0)
	away.now = func() time.Time { return clock } // stands still: the list stays fresh
	away.keyTool = func(request map[string]any) (json.RawMessage, error) {
		if request["op"] == "gktp-open" {
			return json.Marshal(map[string]any{"key": strings.Repeat("01", 16), "random": strings.Repeat("02", 16), "id": id,
				"valid_from": 1000, "valid_to": 5000})
		}
		return json.Marshal(map[string]any{"document": "for " + request["recipient"].(string)})
	}
	handler := newGroupKeyHandler(away, keys.Client(), time.Hour)
	ask := func(user string) int {
		request := httptest.NewRequest(http.MethodGet, "/internal/gktp?group_id="+url.QueryEscape(sharedGroup)+"&user_id="+url.QueryEscape(user), nil)
		asNetworkEntity(request, "server", "secret", "sip:mcptt@b.test")
		recorder := httptest.NewRecorder()
		handler(recorder, request)
		return recorder.Code
	}
	members := func(ids ...string) { home.cfg.Groups[0].Members = append([]string{"sip:alice@a.test"}, ids...) }
	expect := func(step string, bob, dave int) {
		t.Helper()
		if d, b := ask("sip:dave@b.test"), ask("sip:bob@b.test"); d != dave || b != bob {
			t.Errorf("%s: bob %d, dave %d", step, b, d)
		}
	}
	members("sip:bob@b.test", "sip:dave@b.test")
	expect("both members", 200, 200)
	members("sip:bob@b.test")
	id = 8
	expect("dave has left", 200, 403)
	id, listed = 9, false
	expect("a new key without the list", 503, 403)
	listed = true
	expect("the list again", 200, 403)
}

// ------------------------------------------------------------------------------
// TS 24.482 annex A.2.1.3: a request for a partner's server through this system's HTTP proxy.
func TestPartnerProxyTransport(t *testing.T) {
	proxy := httptest.NewTLSServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		writer.Header().Set("X-Seen", request.Host+" "+request.URL.Path+" "+request.Header.Get("Proxy-Authorization"))
	}))
	defer proxy.Close()
	client := &http.Client{Transport: partnerProxyTransport{proxy: strings.TrimPrefix(proxy.URL, "https://"),
		client: "server", secret: "secret", next: proxy.Client().Transport}}
	response, err := client.Get("https://gms.b.test:8443/xcap-root")
	if err != nil {
		t.Fatal(err)
	}
	defer closeQuietly(response.Body)
	if seen := response.Header.Get("X-Seen"); seen != "gms.b.test:8443 /xcap-root Basic c2VydmVyOnNlY3JldA==" {
		t.Errorf("the proxy saw %q", seen)
	}
	cfg := Config{Domain: "a.test", PartnerProxy: "http://proxy", ServerSecret: "x"}
	if cfg.validatePartnerSystems() == nil {
		t.Error("a proxy without https accepted")
	}
}
