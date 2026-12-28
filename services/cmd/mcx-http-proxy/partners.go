//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The HTTP proxy towards the interconnected partner systems (HTTP-3, TS 23.280 clause 10.14, TS 33.180 clauses 6.1.3 and
// 11.1.3). As the exit of this system it takes the requests of its own servers for a partner's (on the listener for
// trusted entities) to the partner's proxy; as the entry it lets a partner's proxy reach the few resources a partner
// needs, and nothing else. Both ends present a certificate, and neither passes on an address of its system.
//
// Specifications: TS 24.482 V19.1.0 (Rel-19), TS 33.180 V19.4.0 (Rel-19), TS 24.481 V19.3.0 (Rel-19).
package main

import (
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path"
	"slices"
	"strings"
	"time"

	"github.com/open-mcx/open-mcx/services/internal/common"
)

// proxyPartner: one partner system ("partners" of the configuration).
type proxyPartner struct {
	Domain string `json:"domain"`
	// The partner's HTTP proxy, an https origin.
	Proxy string `json:"proxy"`
	// The DNS name the certificate of that proxy has; the host of Proxy when empty.
	CertificateName string `json:"certificate_name"`
	// The authorities ("host[:port]") of the partner's servers this system's servers address.
	Authorities []string `json:"authorities"`
}

// partnerProxies: the partners by an authority of theirs, and the handler that reaches each one's proxy.
type partnerProxies struct {
	partners []proxyPartner
	routes   map[string]http.Handler
}

// Requests a partner may send: the methods and the paths (a prefix when it ends with "/").
type partnerResource struct {
	methods, paths []string
}

// What a partner's requests may be, per role.
var partnerResources = map[string][]partnerResource{
	// TS 24.481 clauses 6.2.5.1 and 6.2.5.3: group documents; TS 33.180 clause 11.1.2.2: the GMK for the partner's GMS.
	"gms": {
		{[]string{http.MethodGet}, []string{"/xcap-root/org.openmobilealliance.groups/global/", "/internal/gktp"}},
		// TS 24.481 clauses 6.3.14.3 and 6.3.15.3: the marks of the partner's temporary groups on groups of this system.
		{[]string{http.MethodPost, http.MethodDelete}, []string{"/xcap-root/org.openmobilealliance.groups/global/byGroupID/"}},
	},
	// TS 33.180 annex B.7: what a partner's IdMS needs to verify this IdMS's security tokens.
	"idms": {{[]string{http.MethodGet}, []string{"/.well-known/openid-configuration", "/jwks"}}},
	// Reference point MCData-FD-6 (TS 23.282 clause 6.6.3.1.4), between the content servers.
	"content": {{[]string{http.MethodGet, http.MethodDelete}, []string{partnerFiles}}},
}

// The path of the content server's files for partners, and how long the transfer of one may take, in place of the
// timeouts of other requests.
const (
	partnerFiles       = "/partner/files/"
	partnerFileTimeout = 5 * time.Minute
)

// ------------------------------------------------------------------------------
// Helper: gives the transfer of a file its time.
func fileDeadline(writer http.ResponseWriter, request *http.Request) {
	if strings.HasPrefix(request.URL.Path, partnerFiles) {
		control := http.NewResponseController(writer)
		_ = control.SetWriteDeadline(time.Now().Add(partnerFileTimeout))
	}
}

// ------------------------------------------------------------------------------
// Helper: the name in a partner's certificate.
func (partner proxyPartner) name() string {
	if partner.CertificateName != "" {
		return partner.CertificateName
	}
	if target, err := url.Parse(partner.Proxy); err == nil {
		return target.Hostname()
	}
	return ""
}

// ------------------------------------------------------------------------------
// Helper: leaves nothing of this system's network in a request that goes to another one.
func hideTopology(header http.Header) {
	for name := range header {
		if strings.HasPrefix(name, "X-Forwarded-") || name == "Forwarded" || name == "Via" || name == "X-Real-Ip" ||
			name == "User-Agent" {
			header.Del(name)
		}
	}
	// net/http adds its own User-Agent unless there is an empty one.
	header["User-Agent"] = []string{""}
}

// ------------------------------------------------------------------------------
// TS 33.180 clause 11.1.3 ("The HTTP proxy determines the target HTTP proxy for MC domain B"): the partners' proxies.
func newPartnerProxies(partners []proxyPartner, transport http.RoundTripper) (*partnerProxies, error) {
	out := &partnerProxies{partners: partners, routes: map[string]http.Handler{}}
	for _, partner := range partners {
		target, err := url.Parse(partner.Proxy)
		if err != nil || target.Scheme != "https" || target.Host == "" || target.User != nil ||
			(target.Path != "" && target.Path != "/") || partner.Domain == "" {
			return nil, fmt.Errorf("partner %q requires a domain and an https origin as its proxy", partner.Domain)
		}
		handler := &httputil.ReverseProxy{
			Transport: transport,
			Rewrite: func(proxyRequest *httputil.ProxyRequest) {
				proxyRequest.SetURL(target)
				proxyRequest.Out.URL.Path, proxyRequest.Out.URL.RawPath = proxyRequest.In.URL.Path, proxyRequest.In.URL.RawPath
				// The server meant stays named (RFC 9110 section 7.2); the partner's proxy finds it by that.
				proxyRequest.Out.Host = proxyRequest.In.Host
				hideTopology(proxyRequest.Out.Header)
			},
			ErrorHandler: func(writer http.ResponseWriter, _ *http.Request, err error) {
				log.Printf("partner %s: %v", partner.Domain, err)
				http.Error(writer, "partner system unavailable", http.StatusBadGateway)
			},
		}
		for _, authority := range partner.Authorities {
			if authority == "" || strings.ContainsAny(authority, "/@?# ") {
				return nil, fmt.Errorf("partner %q: %q is not a host[:port]", partner.Domain, authority)
			}
			authority = normalAuthority("https", authority)
			if out.routes[authority] != nil {
				return nil, fmt.Errorf("partner %q: %q is another partner's too", partner.Domain, authority)
			}
			out.routes[authority] = handler
		}
	}
	return out, nil
}

// ------------------------------------------------------------------------------
// Helper: the partner whose proxy a verified client certificate is of; nil for none.
func (proxies *partnerProxies) of(state *tls.ConnectionState) *proxyPartner {
	if state == nil || len(state.VerifiedChains) == 0 {
		return nil
	}
	for index := range proxies.partners {
		partner := &proxies.partners[index]
		if name := partner.name(); name != "" && slices.ContainsFunc(state.PeerCertificates[0].DNSNames,
			func(one string) bool { return strings.EqualFold(one, name) }) {
			return partner
		}
	}
	return nil
}

// ------------------------------------------------------------------------------
// The entry point for the partners' proxies: a request with a partner's certificate, for a resource partners may use, in
// the name of that partner (the user name of its credentials, which the GMS checks). Anything else is refused with 403,
// without saying what there is.
func (proxies *partnerProxies) entry(endpoints map[string]string, transport http.RoundTripper) (http.Handler, error) {
	type server struct {
		role    string
		handler http.Handler
	}
	servers := map[string]server{}
	for role := range partnerResources {
		if endpoints[role] == "" {
			continue
		}
		target, err := url.Parse(endpoints[role])
		if err != nil || target.Scheme != "https" || target.Host == "" {
			return nil, fmt.Errorf("%s requires an HTTPS origin URL", role)
		}
		servers[normalAuthority("https", target.Host)] = server{role, &httputil.ReverseProxy{
			Transport: transport,
			Rewrite: func(proxyRequest *httputil.ProxyRequest) {
				proxyRequest.SetURL(target)
				proxyRequest.Out.URL.Path, proxyRequest.Out.URL.RawPath = proxyRequest.In.URL.Path, proxyRequest.In.URL.RawPath
			},
			ModifyResponse: func(response *http.Response) error {
				for _, name := range []string{"Server", "Via", "X-Powered-By"} {
					response.Header.Del(name)
				}
				return nil
			},
			ErrorHandler: func(writer http.ResponseWriter, _ *http.Request, _ error) {
				http.Error(writer, "upstream unavailable", http.StatusBadGateway)
			},
		}}
	}
	return http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		partner := proxies.of(request.TLS)
		target := servers[normalAuthority("https", request.Host)]
		permitted := partner != nil && target.handler != nil && !request.URL.IsAbs() &&
			path.Clean(request.URL.Path) == request.URL.Path &&
			slices.ContainsFunc(partnerResources[target.role], func(allowed partnerResource) bool {
				return slices.Contains(allowed.methods, request.Method) && slices.ContainsFunc(allowed.paths, func(one string) bool {
					return request.URL.Path == one || strings.HasSuffix(one, "/") && strings.HasPrefix(request.URL.Path, one)
				})
			})
		if user, _, ok := request.BasicAuth(); permitted && ok && !strings.EqualFold(user, partner.Domain) {
			permitted = false
		}
		if !permitted {
			http.Error(writer, "forbidden", http.StatusForbidden)
			return
		}
		request.Body = http.MaxBytesReader(writer, request.Body, 64<<10)
		fileDeadline(writer, request)
		target.handler.ServeHTTP(writer, request)
	}), nil
}

// ------------------------------------------------------------------------------
// Helper: the certificates used between the proxies: this proxy's own there, and the partners' CAs.
func partnerTLS(cert, key, ca string) (*tls.Config, error) {
	own, err := tls.LoadX509KeyPair(cert, key)
	if err != nil {
		return nil, err
	}
	pem, err := os.ReadFile(ca)
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(pem) {
		return nil, errors.New("the partners' CA file contains no certificate")
	}
	return common.TLSProfile(&tls.Config{Certificates: []tls.Certificate{own}, RootCAs: pool, ClientCAs: pool,
		ClientAuth: tls.RequireAndVerifyClientCert}), nil
}

// ------------------------------------------------------------------------------
// Helper: the transport to the partners' proxies.
func partnerTransport(config *tls.Config) *http.Transport {
	return &http.Transport{TLSClientConfig: config, TLSHandshakeTimeout: 5 * time.Second,
		ResponseHeaderTimeout: 10 * time.Second, IdleConnTimeout: 30 * time.Second, MaxIdleConnsPerHost: 8}
}
