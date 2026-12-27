//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Inter-domain identity management (TS 33.180 clause 5.1.4.2): as the primary IdMS, the token exchange that gives a
// user of this system a security token for one partner IdMS; as the partner IdMS, the grant that takes such a token of
// a partner's user and issues the tokens of the account that user has here.
//
// Specifications: TS 33.180 V19.4.0 (Rel-19), TS 24.482 V19.1.0 (Rel-19), RFC 8693, RFC 7523, RFC 7519.
package common

import (
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"time"
)

const (
	grantTokenExchange = "urn:ietf:params:oauth:grant-type:token-exchange"
	grantJWTBearer     = "urn:ietf:params:oauth:grant-type:jwt-bearer"
	tokenTypeJWT       = "urn:ietf:params:oauth:token-type:jwt"
	// A security token is used at once: its lifetime, and the clock difference between the systems (table B.8-1).
	securityTokenTTL    = 5 * time.Minute
	securityTokenLeeway = 30 * time.Second
)

// ------------------------------------------------------------------------------
// TS 33.180 table B.8-1: the claims of a security token.
type securityClaims struct {
	Issuer   string   `json:"iss"`
	Subject  string   `json:"sub"`
	Audience Audience `json:"aud"`
	Expires  int64    `json:"exp"`
	IssuedAt int64    `json:"iat"`
	TokenID  string   `json:"jti,omitempty"`
}

// ------------------------------------------------------------------------------
// Helper: an error of RFC 6749 section 5.2.
func tokenError(writer http.ResponseWriter, code string) {
	writeJSON(writer, http.StatusBadRequest, map[string]string{"error": code})
}

// ------------------------------------------------------------------------------
// Helper: the token endpoint of a partner's IdMS (table B.7.2-1 "resource").
func (partner PartnerSystem) tokenEndpoint() string {
	return strings.TrimRight(partner.Issuer, "/") + "/token"
}

// ------------------------------------------------------------------------------
// TS 33.180 annexes B.7.2 and B.7.3 (RFC 8693 section 2): a security token for the partner IdMS named by "resource", for
// the user of the access token in "subject_token".
func (svc *service) tokenExchangeGrant(writer http.ResponseWriter, request *http.Request) {
	form := request.Form
	resource := form.Get("resource")
	if resource == "" || form.Get("subject_token") == "" || form.Get("subject_token_type") != tokenTypeJWT {
		tokenError(writer, "invalid_request")
		return
	}
	// The table has no client_id; a client that names itself is the registered one.
	if client := form.Get("client_id"); client != "" && client != svc.cfg.OAuthClientID {
		tokenError(writer, "invalid_client")
		return
	}
	partner := slices.IndexFunc(svc.cfg.PartnerSystems, func(partner PartnerSystem) bool {
		return partner.Issuer != "" && partner.tokenEndpoint() == resource
	})
	if partner < 0 {
		tokenError(writer, "invalid_target") // RFC 8693 section 2.2.2
		return
	}
	claims, err := VerifyAccessToken(form.Get("subject_token"), svc.verificationKey, svc.cfg.Issuer, svc.cfg.ServerClientID, svc.now())
	if err != nil || (svc.cfg.AdminAccounts != nil && !svc.accountActive(request.Context(), claims.MCPTTID)) {
		tokenError(writer, "invalid_request") // RFC 8693 section 2.2.2: the subject_token is invalid
		return
	}
	id, err := randomID()
	if err != nil {
		writeJSON(writer, http.StatusInternalServerError, map[string]string{"error": "server_error"})
		return
	}
	now := svc.now()
	token, err := signClaims(securityClaims{Issuer: svc.cfg.Issuer, Subject: claims.MCPTTID,
		Audience: Audience{svc.cfg.OAuthClientID, resource}, Expires: now.Add(securityTokenTTL).Unix(), IssuedAt: now.Unix(),
		TokenID: id}, svc.signingKey)
	if err != nil {
		writeJSON(writer, http.StatusInternalServerError, map[string]string{"error": "server_error"})
		return
	}
	svc.logEvent("security_token_issued", map[string]any{"user": claims.MCPTTID, "partner": svc.cfg.PartnerSystems[partner].Domain})
	writer.Header().Set("Pragma", "no-cache")
	writeJSON(writer, http.StatusOK, map[string]any{"access_token": token, "issued_token_type": tokenTypeJWT,
		"token_type": "Bearer", "expires_in": int(securityTokenTTL / time.Second)})
}

// ------------------------------------------------------------------------------
// TS 33.180 annex B.7.4 (RFC 7523 section 3): the partner system and the user of a security token: signed with the
// key provisioned for its issuer (clause 5.1.4.2), for this IdMS, in time, and of a user of that partner's domain.
func (svc *service) verifySecurityToken(token string) (PartnerSystem, string, error) {
	issuer := unverifiedIssuer(token)
	index := slices.IndexFunc(svc.cfg.PartnerSystems, func(partner PartnerSystem) bool {
		return partner.Issuer == issuer && partner.idmsKey != nil
	})
	if issuer == "" || index < 0 {
		return PartnerSystem{}, "", errors.New("not a partner's IdMS")
	}
	partner := svc.cfg.PartnerSystems[index]
	payload, err := verifiedPayload(token, partner.idmsKey)
	if err != nil {
		return partner, "", err
	}
	var claims securityClaims
	if json.Unmarshal(payload, &claims) != nil {
		return partner, "", errors.New("malformed claims")
	}
	now := svc.now()
	switch {
	case !claims.Audience.Has(strings.TrimRight(svc.cfg.Issuer, "/") + "/token"):
		return partner, claims.Subject, errors.New("another audience")
	case claims.Expires <= now.Add(-securityTokenLeeway).Unix():
		return partner, claims.Subject, errors.New("expired")
	case claims.IssuedAt == 0 || claims.IssuedAt > now.Add(securityTokenLeeway).Unix():
		return partner, claims.Subject, errors.New("issued in the future, or without a time")
	case !validSIPIdentity(claims.Subject) || !strings.EqualFold(uriDomain(claims.Subject), partner.Domain):
		return partner, claims.Subject, errors.New("not a user of the partner's domain")
	}
	return partner, claims.Subject, nil
}

// ------------------------------------------------------------------------------
// TS 33.180 annexes B.7.4 and B.7.5 (RFC 7523 section 2.1): the tokens of the account that the user of a partner's
// security token has in this system.
func (svc *service) jwtBearerGrant(writer http.ResponseWriter, request *http.Request) {
	form := request.Form
	for _, name := range []string{"assertion", "client_id", "scope"} {
		if form.Get(name) == "" {
			tokenError(writer, "invalid_request")
			return
		}
	}
	if form.Get("client_id") != svc.cfg.OAuthClientID {
		tokenError(writer, "invalid_client")
		return
	}
	partner, primary, err := svc.verifySecurityToken(form.Get("assertion"))
	if err != nil {
		svc.logEvent("security_token_refused", map[string]any{"partner": partner.Domain, "user": primary, "reason": err.Error()})
		tokenError(writer, "invalid_grant")
		return
	}
	// The example of the annex separates the scopes by commas, RFC 6749 section 3.3 by spaces.
	scope := strings.Join(strings.Fields(strings.ReplaceAll(form.Get("scope"), ",", " ")), " ")
	for _, word := range strings.Fields(scope) {
		if !slices.Contains(supportedScopes, word) {
			tokenError(writer, "invalid_scope")
			return
		}
	}
	user, err := svc.partnerAccount(request, primary)
	if errors.Is(err, errNoAccount) {
		svc.logEvent("security_token_refused", map[string]any{"partner": partner.Domain, "user": primary, "reason": "no account"})
		tokenError(writer, "invalid_grant")
		return
	}
	if err != nil {
		writeJSON(writer, http.StatusServiceUnavailable, map[string]string{"error": "temporarily_unavailable"})
		return
	}
	svc.logEvent("partner_user_signed_in", map[string]any{"partner": partner.Domain, "user": primary, "account": user.MCPTTID})
	svc.issueTokens(writer, user, scope, "", refreshRecord{Login: user.Username, ClientID: svc.cfg.OAuthClientID, Scope: scope,
		Partner: partner.Domain})
}

// ------------------------------------------------------------------------------
// Helper: the active account of a partner's user in this system (User.PrimaryMCPTTID); errNoAccount for none.
func (svc *service) partnerAccount(request *http.Request, primary string) (User, error) {
	if svc.cfg.AdminAccounts != nil {
		managed, err := svc.lookupAccount(request.Context(), "primary_mcptt_id", primary)
		if err == nil && (managed.Status != "active" || managed.PrimaryMCPTTID != primary) {
			err = errNoAccount
		}
		return managed.user(), err
	}
	for _, user := range svc.cfg.Users {
		if user.PrimaryMCPTTID == primary {
			return user, nil
		}
	}
	return User{}, errNoAccount
}
