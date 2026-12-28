//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

package common

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// ------------------------------------------------------------------------------
// Helper: the content servers of the domains a.test and b.test, partners of each other.
func partnerContentServers(t *testing.T) (map[string]*service, map[string]*httptest.Server) {
	t.Helper()
	services, servers := map[string]*service{}, map[string]*httptest.Server{}
	for _, domain := range []string{"a.test", "b.test"} {
		svc := &service{ctx: t.Context(), role: RoleContent, dataDir: t.TempDir(), now: time.Now}
		svc.cfg.Domain, svc.cfg.ServerClientID, svc.cfg.ServerSecret = domain, "server", "inside "+domain
		svc.cfg.MCDataService.ServiceURI = "sip:mcdata@" + domain
		svc.cfg.Endpoints.Content = "https://content/files"
		for _, home := range []string{"a.test", "b.test"} {
			svc.cfg.Groups = append(svc.cfg.Groups, Group{ID: "sip:shared@" + home, Members: []string{"sip:alice@a.test", "sip:bob@b.test"},
				MCData: &GroupMCData{Members: []string{"sip:alice.data@a.test", "sip:bob.data@b.test"}}})
		}
		svc.cfg.Groups = append(svc.cfg.Groups, Group{ID: "sip:private@" + domain, Members: []string{"sip:x@" + domain}, MCData: &GroupMCData{}})
		mux := http.NewServeMux()
		svc.routesContent(mux)
		services[domain], servers[domain] = svc, httptest.NewTLSServer(mux)
		t.Cleanup(servers[domain].Close)
	}
	for domain, other := range map[string]string{"a.test": "b.test", "b.test": "a.test"} {
		services[domain].cfg.PartnerSystems = []PartnerSystem{{Domain: other, ContentServer: servers[other].URL, Secret: partnerProof}}
		services[domain].partnerDocs.client = map[string]*http.Client{other: servers[other].Client()}
	}
	return services, servers
}

// ------------------------------------------------------------------------------
// Helper: a file held by a content server.
func heldFile(t *testing.T, svc *service, id, group, contents string) StoredFile {
	t.Helper()
	file := StoredFile{ID: strings.Repeat(id, 32), Name: "map 1.png", Size: int64(len(contents)), Owner: "sip:alice.data@" + svc.cfg.Domain, Group: group}
	if err := os.MkdirAll(svc.fileDir(file.ID), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(svc.fileDir(file.ID), "payload"), []byte(contents), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := svc.saveStoredFile(file); err != nil {
		t.Fatal(err)
	}
	return file
}

// ------------------------------------------------------------------------------
// Helper: an authenticated request to a content server: its status and body.
func contentRequest(t *testing.T, server *httptest.Server, method, target, user, password, body string) (int, string) {
	t.Helper()
	request, err := http.NewRequestWithContext(context.Background(), method, server.URL+target, strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	request.SetBasicAuth(user, password)
	if user == "server" { // the MCData server of the content server's own system
		for _, domain := range []string{"a.test", "b.test"} {
			if strings.HasPrefix(password, "inside "+domain) {
				request.Header.Set(assertedIdentityHeader, `"sip:mcdata@`+domain+`"`)
			}
		}
	}
	response, err := server.Client().Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer closeQuietly(response.Body)
	raw, _ := io.ReadAll(response.Body)
	return response.StatusCode, string(raw)
}

// ------------------------------------------------------------------------------
// Helper: the MCData server registers a partner's file: the status and the link for its own users.
func registerFile(t *testing.T, server *httptest.Server, partner, link string) (int, string) {
	password := map[string]string{"a.test": "inside b.test", "b.test": "inside a.test", "c.test": "inside b.test"}[partner]
	t.Helper()
	body, _ := json.Marshal(map[string]string{"partner": partner, "url": link})
	status, raw := contentRequest(t, server, http.MethodPost, "/internal/partner-files", "server", password, string(body))
	var answer struct {
		Location string `json:"location"`
	}
	_ = json.Unmarshal([]byte(raw), &answer)
	return status, answer.Location
}

// ------------------------------------------------------------------------------
// Helper: waits until a content server no longer holds a file.
func waitGone(t *testing.T, svc *service, id string) {
	t.Helper()
	for range 100 {
		if _, err := svc.storedFile(id); err != nil {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("%s still holds %s", svc.cfg.Domain, id)
}

// ------------------------------------------------------------------------------
// A file of a partner gets a link of this content server, is fetched at the first download only, and goes with the original.
func TestPartnerFile(t *testing.T) {
	services, servers := partnerContentServers(t)
	home, there := services["a.test"], services["b.test"]
	file := heldFile(t, home, "a", "", "the map")
	status, link := registerFile(t, servers["b.test"], "a.test", home.fileLocation(file))
	copied := path.Base(path.Dir(link))
	if status != http.StatusOK || copied == file.ID || !strings.HasSuffix(link, "/map%201.png") {
		t.Fatalf("registered: %d %s", status, link)
	}
	if again, same := registerFile(t, servers["b.test"], "a.test", home.fileLocation(file)); again != http.StatusOK || same != link {
		t.Fatalf("registered again: %d %s", again, same)
	}
	if _, err := os.Stat(filepath.Join(there.fileDir(copied), "payload")); err == nil {
		t.Fatal("fetched before the first download")
	}
	download := "/mcdata/files/" + copied + "/map%201.png"
	if status, body := contentRequest(t, servers["b.test"], http.MethodGet, download, "server", "inside b.test", ""); status != http.StatusOK || body != "the map" {
		t.Fatalf("download: %d %s", status, body)
	}
	// The copy serves while the partner cannot be reached.
	partner := &there.cfg.PartnerSystems[0]
	address := partner.ContentServer
	partner.ContentServer = "https://127.0.0.1:1"
	if status, body := contentRequest(t, servers["b.test"], http.MethodGet, download, "server", "inside b.test", ""); status != http.StatusOK || body != "the map" {
		t.Fatalf("download of the copy: %d %s", status, body)
	}
	partner.ContentServer = address
	if status, _ := contentRequest(t, servers["a.test"], http.MethodDelete, "/internal/files/"+file.ID, "server", "inside a.test", ""); status != http.StatusOK {
		t.Fatalf("delete: %d", status)
	}
	waitGone(t, there, copied)
}

// ------------------------------------------------------------------------------
// A partner that could not be told of a removed file finds out at the next check.
func TestPartnerFileCheck(t *testing.T) {
	services, servers := partnerContentServers(t)
	home, there := services["a.test"], services["b.test"]
	file := heldFile(t, home, "a", "", "the map")
	_, link := registerFile(t, servers["b.test"], "a.test", home.fileLocation(file))
	there.checkPartnerFiles(time.Now())
	if _, err := there.storedFile(path.Base(path.Dir(link))); err != nil {
		t.Fatal("a file that exists was removed")
	}
	if err := os.RemoveAll(home.fileDir(file.ID)); err != nil {
		t.Fatal(err)
	}
	there.checkPartnerFiles(time.Now())
	waitGone(t, there, path.Base(path.Dir(link)))
}

// ------------------------------------------------------------------------------
// A file sent to a group of the partner is controlled there: the end of its availability there removes the original; the
// link the partner sends back for the members here is the original's.
func TestPartnerGroupFile(t *testing.T) {
	services, servers := partnerContentServers(t)
	home, there := services["a.test"], services["b.test"]
	file := heldFile(t, home, "a", "sip:shared@b.test", "the map")
	_, link := registerFile(t, servers["b.test"], "a.test", home.fileLocation(file))
	if status, same := registerFile(t, servers["a.test"], "b.test", link); status != http.StatusOK || same != home.fileLocation(file) {
		t.Fatalf("sent back: %d %s", status, same)
	}
	copied, err := there.storedFile(path.Base(path.Dir(link)))
	if err != nil {
		t.Fatal(err)
	}
	there.dropFile(copied, "")
	waitGone(t, home, file.ID)
}

// ------------------------------------------------------------------------------
// What a partner's content server is refused: no credentials, a file of a group it has no part in, the removal of a file
// that was not sent to a group of its own; and what is not taken from a partner.
func TestPartnerFileRefused(t *testing.T) {
	services, servers := partnerContentServers(t)
	home := services["a.test"]
	single, private := heldFile(t, home, "a", "", "the map"), heldFile(t, home, "b", "sip:private@a.test", "inside")
	shared := heldFile(t, home, "c", "sip:shared@a.test", "the map")
	for _, check := range []struct {
		method, target, user, password string
		status                         int
	}{
		{http.MethodGet, single.ID, "b.test", "wrong", http.StatusUnauthorized},
		{http.MethodGet, single.ID, "c.test", partnerProof, http.StatusUnauthorized},
		{http.MethodGet, private.ID, "b.test", partnerProof, http.StatusNotFound},
		{http.MethodGet, private.ID + "/payload", "b.test", partnerProof, http.StatusNotFound},
		{http.MethodGet, shared.ID + "/payload", "b.test", partnerProof, http.StatusOK},
		{http.MethodDelete, single.ID, "b.test", partnerProof, http.StatusNotFound},
		{http.MethodDelete, shared.ID, "b.test", partnerProof, http.StatusNotFound},
	} {
		if status, _ := contentRequest(t, servers["a.test"], check.method, "/partner/files/"+check.target, check.user, check.password, ""); status != check.status {
			t.Errorf("%s %s as %s: %d, not %d", check.method, check.target, check.user, status, check.status)
		}
	}
	for _, link := range []string{"https://content/files/mcdata/files/../../etc/passwd", home.fileLocation(private),
		"https://content/files/mcdata/files/" + single.ID + "/other.png"} {
		if status, _ := registerFile(t, servers["b.test"], "a.test", link); status != http.StatusNotFound {
			t.Errorf("registered %s: %d", link, status)
		}
	}
	if status, _ := registerFile(t, servers["b.test"], "c.test", home.fileLocation(single)); status != http.StatusBadRequest {
		t.Errorf("registered a file of no partner: %d", status)
	}
}
