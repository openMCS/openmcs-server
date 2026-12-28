//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

package main

import (
	"crypto/tls"
	"crypto/x509"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

// ------------------------------------------------------------------------------
// TS 33.180 clause 11.1.3: from a server of system a through a's proxy and b's proxy to b's GMS: the GMS sees the
// partner's credentials and no address of a; only group documents and the group key are let in, only with the
// certificate and in the name of the partner.
func TestPartnerProxies(test *testing.T) {
	gms := httptest.NewTLSServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		for name := range request.Header {
			if strings.HasPrefix(name, "X-Forwarded") || name == "Forwarded" || name == "Proxy-Authorization" {
				test.Errorf("%s passed on", name)
			}
		}
		user, _, _ := request.BasicAuth()
		writer.Header().Set("X-Seen", request.URL.RequestURI()+" "+user+" "+request.Header.Get("X-3GPP-Asserted-Identity"))
	}))
	defer gms.Close()
	gmsAddress, _ := url.Parse(gms.URL)

	entering, err := newPartnerProxies([]proxyPartner{{Domain: "a.test", Proxy: "https://proxy.a.test:9444"}}, nil)
	if err != nil {
		test.Fatal(err)
	}
	entry, err := entering.entry(map[string]string{"gms": gms.URL, "cms": gms.URL + "0"}, gms.Client().Transport)
	if err != nil {
		test.Fatal(err)
	}
	certificate := &x509.Certificate{DNSNames: []string{"proxy.a.test"}}
	partnerState := &tls.ConnectionState{PeerCertificates: []*x509.Certificate{certificate},
		VerifiedChains: [][]*x509.Certificate{{certificate}}}
	state := partnerState
	outside := httptest.NewTLSServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		request.TLS = state
		entry.ServeHTTP(writer, request)
	}))
	defer outside.Close()

	leaving, err := newPartnerProxies([]proxyPartner{{Domain: "b.test", Proxy: outside.URL,
		Authorities: []string{gmsAddress.Host}}}, outside.Client().Transport)
	if err != nil {
		test.Fatal(err)
	}
	trusted, err := trustedHandlerWith(map[string]string{"cms": "https://cms.a.test"}, nil, nil,
		trustedOptions{clientID: "server", secret: "secret", limit: 1 << 20, partners: leaving})
	if err != nil {
		test.Fatal(err)
	}
	ask := func(method, target, user string) *httptest.ResponseRecorder {
		request := httptest.NewRequest(method, target, nil)
		request.Host = gmsAddress.Host
		request.RemoteAddr = "10.9.8.7:1234"
		request.Header.Set("X-3GPP-Asserted-Identity", `"sip:gms@a.test"`)
		request.SetBasicAuth(user, "shared-secret")
		request.Header.Set("Proxy-Authorization", "Basic c2VydmVyOnNlY3JldA==")
		recorder := httptest.NewRecorder()
		trusted.ServeHTTP(recorder, request)
		return recorder
	}
	document := "/xcap-root/org.openmobilealliance.groups/global/byGroupID/sip:shared%40b.test"
	if got := ask("GET", document, "a.test"); got.Code != 200 || got.Header().Get("X-Seen") != document+` a.test "sip:gms@a.test"` {
		test.Errorf("group document: %d %q", got.Code, got.Header().Get("X-Seen"))
	}
	if got := ask("GET", "/internal/gktp?group_id=x", "a.test"); got.Code != 200 {
		test.Errorf("group key: %d", got.Code)
	}
	mark := document + "/~~/group/list-service/x:on-network-regrouped%5B@temporary-MCPTT-group-ID=%22sip:t@a.test%22%5D?xmlns(x=y)"
	for _, method := range []string{"POST", "DELETE"} {
		if got := ask(method, mark, "a.test"); got.Code != 200 || !strings.HasPrefix(got.Header().Get("X-Seen"), mark) {
			test.Errorf("%s of a regroup mark: %d %q", method, got.Code, got.Header().Get("X-Seen"))
		}
	}
	for _, tc := range []struct{ method, target, user string }{
		{"POST", "/internal/gktp", "a.test"},
		{"PUT", document, "a.test"},
		{"GET", document, "c.test"},
		{"GET", "/internal/group?id=x", "a.test"},
		{"GET", "/xcap-root/org.openmobilealliance.groups/users/sip:x/doc", "a.test"},
		{"GET", "/internal/configuration-document?auid=x", "a.test"},
	} {
		if got := ask(tc.method, tc.target, tc.user); got.Code != http.StatusForbidden {
			test.Errorf("%s %s as %s: %d, want 403", tc.method, tc.target, tc.user, got.Code)
		}
	}
	// Reference point MCData-FD-6: only the partners' path of the content server.
	files, err := entering.entry(map[string]string{"content": gms.URL}, gms.Client().Transport)
	if err != nil {
		test.Fatal(err)
	}
	entry = files
	for _, tc := range []struct {
		method, target string
		status         int
	}{
		{"GET", "/partner/files/x/payload", 200}, {"DELETE", "/partner/files/x", 200},
		{"GET", "/mcdata/files/x/plan.txt", 403}, {"POST", "/partner/files/x", 403}, {"GET", document, 403},
	} {
		if got := ask(tc.method, tc.target, "a.test"); got.Code != tc.status {
			test.Errorf("%s %s of the content server: %d, want %d", tc.method, tc.target, got.Code, tc.status)
		}
	}
	entry, _ = entering.entry(map[string]string{"gms": gms.URL}, gms.Client().Transport)
	other := &x509.Certificate{DNSNames: []string{"proxy.c.test"}}
	for name, one := range map[string]*tls.ConnectionState{
		"another certificate": {PeerCertificates: []*x509.Certificate{other}, VerifiedChains: [][]*x509.Certificate{{other}}},
		"unverified":          {PeerCertificates: []*x509.Certificate{certificate}},
	} {
		state = one
		if got := ask("GET", document, "a.test"); got.Code != http.StatusForbidden {
			test.Errorf("%s: %d, want 403", name, got.Code)
		}
	}
	for _, wrong := range []proxyPartner{{Domain: "b.test", Proxy: "http://b.test"}, {Proxy: "https://b.test"},
		{Domain: "b.test", Proxy: "https://b.test", Authorities: []string{"gms/x"}}} {
		if _, err := newPartnerProxies([]proxyPartner{wrong}, nil); err == nil {
			test.Errorf("%+v accepted", wrong)
		}
	}
}
