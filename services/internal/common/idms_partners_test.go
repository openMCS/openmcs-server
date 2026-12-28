//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Tests of inter-domain identity management (TS 33.180 clause 5.1.4.2 and annex B.7) and of the systems a user may
// migrate to in the user profile (TS 24.484 clause 8.3.2.1 item 10 g xii).
package common

import (
	"crypto/rsa"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"encoding/xml"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

const partnerToken = "https://idms.other.test/token"

// ------------------------------------------------------------------------------
// Helper: the configurations of two partner systems, mcx.test and other.test, whose user alice@mcx.test has the account
// visitor@other.test, and the signing key of each IdMS.
func partnerConfigs(test *testing.T) (home, away Config, homeKey, awayKey *rsa.PrivateKey) {
	test.Helper()
	homeKey, awayKey = testKey(test), testKey(test)
	raw, err := x509.MarshalPKIXPublicKey(&homeKey.PublicKey)
	if err != nil {
		test.Fatal(err)
	}
	keyFile := filepath.Join(test.TempDir(), "idms-home.pem")
	if err := os.WriteFile(keyFile, pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: raw}), 0o600); err != nil {
		test.Fatal(err)
	}
	home, away = testConfig(), testConfig()
	home.PartnerSystems = []PartnerSystem{{Domain: "other.test", Issuer: "https://idms.other.test", OAuthClientID: "other-client",
		ServiceURI: "sip:mcptt@other.test", MCVideoService: MCVideoServiceConfig{ServiceURI: "sip:mcvideo@other.test"},
		MCDataService: MCDataServiceConfig{ServiceURI: "sip:mcdata@other.test"}, UEInitConfig: &UEInitConfig{PLMN: "001-02"},
		Endpoints: Endpoints{GMS: "https://gms.other.test", CMS: "https://cms.other.test", KMS: "https://kms.other.test"}}}
	home.Users[0].MigrateTo, home.Users[0].MCVideoID = []string{"other.test"}, "sip:alice.video@mcx.test"
	home.Users[0].MCDataID, home.Users[0].MCData = "sip:alice.data@mcx.test", &MCDataPolicy{TransmitData: true}
	away.Domain, away.Issuer = "other.test", "https://idms.other.test"
	away.Users = []User{{Username: "visitor", PrimaryMCPTTID: "sip:alice@mcx.test", MCID: "visitor-mc",
		PrimaryMCVideoID: "sip:alice.video@mcx.test", MCVideoID: "sip:visitor.video@other.test",
		PrimaryMCDataID: "sip:alice.data@mcx.test", MCDataID: "sip:visitor.data@other.test",
		MCPTTID: "sip:visitor@other.test", SIPURI: "sip:visitor@ims.other.test", ClientID: "visitor-device"}}
	away.Groups = nil
	away.PartnerSystems = []PartnerSystem{{Domain: "mcx.test", Issuer: "https://idms.mcx.test", IDMSKeyFile: keyFile}}
	return home, away, homeKey, awayKey
}

// ------------------------------------------------------------------------------
// Helper: a token request; returns the status and the members of the answer.
func tokenRequest(test *testing.T, handler http.Handler, form url.Values) (int, map[string]any) {
	test.Helper()
	rr := httptest.NewRecorder()
	handler.ServeHTTP(rr, formRequest(http.MethodPost, "/token", form))
	var body map[string]any
	if err := json.Unmarshal(rr.Body.Bytes(), &body); err != nil {
		test.Fatal(err)
	}
	return rr.Code, body
}

// ------------------------------------------------------------------------------
// TestPartnerSignIn: alice's access token becomes a security token for one partner, and that the tokens of alice's
// account there, with a refresh token that works; everything else is refused.
func TestPartnerSignIn(test *testing.T) {
	home, away, homeKey, awayKey := partnerConfigs(test)
	primary, partner := newTestHandler(test, RoleIDMS, home, homeKey), newTestHandler(test, RoleIDMS, away, awayKey)
	claims, err := newClaims(home, home.Users[0], home.ServerClientID, "access", "", testNow)
	if err != nil {
		test.Fatal(err)
	}
	claims.Scope = "openid 3gpp:mc:ptt_service"
	access, err := signToken(claims, homeKey)
	if err != nil {
		test.Fatal(err)
	}
	exchange := url.Values{"grant_type": {grantTokenExchange}, "resource": {partnerToken}, "subject_token": {access},
		"subject_token_type": {tokenTypeJWT}}
	status, body := tokenRequest(test, primary, exchange)
	if status != http.StatusOK || body["issued_token_type"] != tokenTypeJWT || body["token_type"] != "Bearer" {
		test.Fatalf("token exchange: %d %v", status, body)
	}
	security := body["access_token"].(string)
	for name, change := range map[string]string{"resource": "https://idms.third.test/token", "subject_token": security,
		"subject_token_type": "urn:ietf:params:oauth:token-type:access_token", "client_id": "somebody"} {
		bad := url.Values{}
		for key, value := range exchange {
			bad[key] = value
		}
		bad.Set(name, change)
		if status, body := tokenRequest(test, primary, bad); status != http.StatusBadRequest {
			test.Errorf("token exchange with %s=%s: %d %v", name, change, status, body)
		}
	}

	grant := func(assertion, scope string) (int, map[string]any) {
		return tokenRequest(test, partner, url.Values{"grant_type": {grantJWTBearer}, "assertion": {assertion},
			"client_id": {away.OAuthClientID}, "scope": {scope}})
	}
	status, body = grant(security, "openid 3gpp:mc:ptt_service,3gpp:mc:ptt_group_management_service")
	if status != http.StatusOK {
		test.Fatalf("jwt-bearer: %d %v", status, body)
	}
	there, err := VerifyAccessToken(body["access_token"].(string), &awayKey.PublicKey, away.Issuer, away.ServerClientID, testNow)
	if err != nil || there.MCPTTID != "sip:visitor@other.test" || there.PrimaryMCPTTID != "sip:alice@mcx.test" ||
		there.PrimaryMCVideoID != "sip:alice.video@mcx.test" || there.PrimaryMCDataID != "sip:alice.data@mcx.test" ||
		there.Scope != "openid 3gpp:mc:ptt_service 3gpp:mc:ptt_group_management_service" {
		test.Fatalf("access token of the partner: %+v %v", there, err)
	}
	if status, body := tokenRequest(test, partner, url.Values{"grant_type": {"refresh_token"}, "client_id": {away.OAuthClientID},
		"refresh_token": {body["refresh_token"].(string)}}); status != http.StatusOK {
		test.Errorf("refresh in the partner system: %d %v", status, body)
	}

	good := securityClaims{Issuer: home.Issuer, Subject: "sip:alice@mcx.test", Audience: Audience{"mcx-client", partnerToken},
		Expires: testNow.Add(time.Minute).Unix(), IssuedAt: testNow.Unix()}
	for name, change := range map[string]func(*securityClaims){
		"audience": func(claims *securityClaims) {
			claims.Audience = Audience{"mcx-client", "https://idms.third.test/token"}
		},
		"issuer":          func(claims *securityClaims) { claims.Issuer = "https://idms.third.test" },
		"expired":         func(claims *securityClaims) { claims.Expires = testNow.Add(-time.Minute).Unix() },
		"no issue time":   func(claims *securityClaims) { claims.IssuedAt = 0 },
		"future":          func(claims *securityClaims) { claims.IssuedAt = testNow.Add(time.Hour).Unix() },
		"user without":    func(claims *securityClaims) { claims.Subject = "sip:bob@mcx.test" },
		"user of another": func(claims *securityClaims) { claims.Subject = "sip:visitor@other.test" },
	} {
		claims := good
		change(&claims)
		token, err := signClaims(claims, homeKey)
		if err != nil {
			test.Fatal(err)
		}
		if status, body := grant(token, "openid"); status != http.StatusBadRequest || body["error"] != "invalid_grant" {
			test.Errorf("%s: %d %v", name, status, body)
		}
	}
	forged, err := signClaims(good, awayKey)
	if err != nil {
		test.Fatal(err)
	}
	for name, token := range map[string]string{"another key": forged, "an access token": access} {
		if status, _ := grant(token, "openid"); status != http.StatusBadRequest {
			test.Errorf("%s: %d", name, status)
		}
	}
	if status, body := grant(security, "openid everything"); status != http.StatusBadRequest || body["error"] != "invalid_scope" {
		test.Errorf("unknown scope: %d %v", status, body)
	}
}

// ------------------------------------------------------------------------------
// TestMigratableSystems: the user profile names the partner system with its UE initial configuration, valid against the
// schema, and the rights read back from the document are those of the configuration.
func TestMigratableSystems(test *testing.T) {
	home, away, homeKey, _ := partnerConfigs(test)
	newTestHandler(test, RoleCMS, home, homeKey) // checkProfileDocuments
	svc := &service{cfg: home}
	user := home.Users[0]
	raw, err := xml.Marshal(svc.servedProfileXML(user).completed(user))
	if err != nil {
		test.Fatal(err)
	}
	for _, want := range []string{"<PartnerMCPTTSystemId>sip:other.test</PartnerMCPTTSystemId>", `domain="other.test"`,
		"<idms-token-endpoint>" + partnerToken + "<", `PLMN="001-02"`, "<Idm-Client-Id>other-client<"} {
		if !strings.Contains(string(raw), want) {
			test.Errorf("no %s in %s", want, raw)
		}
	}
	var doc profileXML
	if err := xml.Unmarshal(raw, &doc); err != nil {
		test.Fatal(err)
	}
	if got := applyProfile(User{}, doc).MigrateTo; len(got) != 1 || got[0] != "other.test" {
		test.Errorf("migrate_to read back: %v", got)
	}
	if got := applyProfile(user, profileXML{}).MigrateTo; got != nil {
		test.Errorf("migrate_to without a profile: %v", got)
	}
	// The MCVideo user profile, for a partner with an MCVideo server.
	video, err := svc.mcvideoProfileXML(user)
	if err != nil {
		test.Fatal(err)
	}
	if raw, err = xml.Marshal(video.completed(user)); err != nil {
		test.Fatal(err)
	}
	if err := mcvideoProfileConstraints(raw, user.MCVideoID, mcvideoProfileDocumentName(user.profileIndex())); err != nil {
		test.Error(err)
	}
	for _, want := range []string{"<PartnerMCVideoSystemId>sip:other.test</PartnerMCVideoSystemId>", "sip:mcvideo@other.test"} {
		if !strings.Contains(string(raw), want) {
			test.Errorf("no %s in %s", want, raw)
		}
	}
	if got := svc.mcvideoMigrateTo(user, nil); len(got) != 1 || got[0] != "other.test" {
		test.Errorf("migrate_to of MCVideo: %v", got)
	}
	// The MCData user profile, for a partner with an MCData server.
	if raw, err = xml.Marshal(svc.mcdataProfileXML(user).completed(svc, user)); err != nil {
		test.Fatal(err)
	}
	if err := mcdataProfileConstraints(raw, user.MCDataID, mcdataProfileDocumentName(user.profileIndex())); err != nil {
		test.Error(err)
	}
	for _, want := range []string{"<PartnerMCDataSystemId>sip:other.test</PartnerMCDataSystemId>", "sip:mcdata@other.test"} {
		if !strings.Contains(string(raw), want) {
			test.Errorf("no %s in %s", want, raw)
		}
	}
	if got := svc.mcdataMigrateTo(user, nil); len(got) != 1 || got[0] != "other.test" {
		test.Errorf("migrate_to of MCData: %v", got)
	}
	home.PartnerSystems[0].MCDataService.ServiceURI = ""
	if got := home.mcdataMigratablePartners(user); got != nil {
		test.Errorf("a partner without MCData: %v", got)
	}
	home.PartnerSystems[0].MCVideoService.ServiceURI = ""
	if got := home.mcvideoMigratablePartners(user); got != nil {
		test.Errorf("a partner without MCVideo: %v", got)
	}
	home.Users[0].MigrateTo = []string{"third.test"}
	if home.Validate() == nil {
		test.Error("migration to a system that is no partner")
	}
	for name, change := range map[string]func(*User){
		"of another domain":          func(user *User) { user.PrimaryMCVideoID = "sip:alice.video@third.test" },
		"without an MCVideo ID":      func(user *User) { user.MCVideoID = "" },
		"with MCData of another":     func(user *User) { user.PrimaryMCDataID = "sip:alice.data@third.test" },
		"without an MCData ID":       func(user *User) { user.MCDataID = "" },
		"without a primary MCPTT ID": func(user *User) { user.PrimaryMCPTTID, user.Password = "", "x" },
	} {
		wrong := away
		wrong.Users = slices.Clone(away.Users)
		change(&wrong.Users[0])
		if wrong.Validate() == nil {
			test.Errorf("primary IDs %s accepted", name)
		}
	}
	away.PartnerSystems[0].IDMSKeyFile = ""
	if away.Validate() == nil {
		test.Error("an account of a partner's user without the partner's key")
	}
}
