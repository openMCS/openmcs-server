//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Groups shared between interconnected systems (TS 23.280 clause 10.2.7). A group belongs to the system of its domain.
// Its GMS gives a partner's GMS the group document with the partner's own members only, and the group key encrypted to
// that GMS (TS 33.180 clause 11.1.2.2). The partner's GMS stores both, serves the document to its own servers and
// clients, and distributes the key to its own members.
//
// Specifications: TS 24.481 V19.3.0 (Rel-19), TS 23.280 V19.10.1 (Rel-19), TS 33.180 V19.4.0 (Rel-19).
package common

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// How long a stored copy is used without asking the partner's GMS again, and the longest wait for its answer.
const (
	partnerFreshness = 2 * time.Second
	partnerTimeout   = 5 * time.Second
)

// ------------------------------------------------------------------------------
// The stored group documents of the partner systems (TS 23.280 clause 10.2.7.3 step 5), by group ID.
type partnerDocuments struct {
	mu     sync.Mutex
	held   map[string]*partnerDocument
	client map[string]*http.Client // by partner domain
}

// ------------------------------------------------------------------------------
// One group document of a partner system: as stored, with the entity tag the partner's GMS gave it.
type partnerDocument struct {
	mu      sync.Mutex
	ID      string `json:"id"`
	XML     []byte `json:"xml"`
	ETag    string `json:"etag"`
	checked time.Time
	stale   bool // a newer group key came since: the members are to be read again before it is given out
}

// ------------------------------------------------------------------------------
// Helper: the partner system a group belongs to; nil for a group of this system and for a partner without a GMS.
func (svc *service) groupPartner(id string) *PartnerSystem {
	if partner := svc.cfg.partnerOf(id); partner != nil && partner.GMS != "" {
		return partner
	}
	return nil
}

// ------------------------------------------------------------------------------
// TS 23.280 clause 10.2.7.2 NOTE 3: a group as a partner sees it: its own members only, also where the priority policy
// (its "..._users" lists) and the floor priorities name users.
func (partner PartnerSystem) members(group Group) Group {
	keep := func(id string) bool { return validSIPIdentity(id) && strings.EqualFold(uriDomain(id), partner.Domain) }
	out := onlyMembers(group, keep)
	out.PriorityPolicy, out.FloorPriorityCaps = keptPolicy(group.PriorityPolicy, keep), keptCaps(group.FloorPriorityCaps, keep)
	if out.MCVideo != nil {
		video := *out.MCVideo
		video.PriorityPolicy, video.FloorPriorityCaps = keptPolicy(video.PriorityPolicy, keep), keptCaps(video.FloorPriorityCaps, keep)
		out.MCVideo = &video
	}
	return out
}

// ------------------------------------------------------------------------------
// Helper: a priority policy whose lists of users hold only those a filter keeps.
func keptPolicy(policy map[string]interface{}, keep func(string) bool) map[string]interface{} {
	out := maps.Clone(policy)
	for name := range policy {
		if strings.HasSuffix(name, "_users") {
			out[name] = slices.DeleteFunc(slices.Clone(policyIDs(policy, name)), func(id string) bool { return !keep(id) })
		}
	}
	return out
}

// ------------------------------------------------------------------------------
// Helper: the floor priorities of the users a filter keeps.
func keptCaps(caps map[string]uint8, keep func(string) bool) map[string]uint8 {
	out := maps.Clone(caps)
	maps.DeleteFunc(out, func(id string, _ uint8) bool { return !keep(id) })
	return out
}

// ------------------------------------------------------------------------------
// TS 24.481 clause 6.2.5.1: the partner whose GMS sent a request: its X-3GPP-Asserted-Identity is in the authorized
// GMS list, and the request carries the partner's credentials; nil for any other request.
func (svc *service) partnerGMS(request *http.Request) *PartnerSystem {
	asserted := request.Header.Values(assertedIdentityHeader)
	username, password, basic := request.BasicAuth()
	if svc.role != RoleGMS || len(asserted) != 1 || !basic {
		return nil
	}
	identity := strings.Trim(strings.TrimSpace(asserted[0]), `"`)
	for index := range svc.cfg.PartnerSystems {
		partner := &svc.cfg.PartnerSystems[index]
		if partner.GMS != "" && partner.GMSServiceURI == identity && strings.EqualFold(partner.Domain, username) &&
			secureEqual(password, partner.Secret) {
			return partner
		}
	}
	return nil
}

// ------------------------------------------------------------------------------
// TS 23.280 clause 10.2.7.3 step 3: the group document for a partner's GMS, of a group of this system with members in
// the partner's; 404 for any other group, which the partner learns nothing about.
func (svc *service) servePartnerGMS(writer http.ResponseWriter, request *http.Request, partner *PartnerSystem, id string, withList bool) {
	if svc.cfg.partnerOf(id) == nil {
		if group, ok := svc.group(id); ok {
			if shared := partner.members(group); svc.sharedWith(partner, group) {
				raw, err := svc.cfg.groupDocument(shared, withList)
				if err != nil {
					writeJSON(writer, http.StatusInternalServerError, map[string]string{"error": "server_error"})
					return
				}
				writeDocument(writer, request, raw, groupDocumentMIME)
				return
			}
		}
	}
	writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
}

// ------------------------------------------------------------------------------
// Helper: a request to a partner's GMS, which names this GMS (TS 24.482 annex A.2.1.3) and its credentials.
func (svc *service) askPartner(ctx context.Context, partner *PartnerSystem, target string, headers map[string]string) (*http.Response, []byte, error) {
	return svc.sendPartner(ctx, partner, http.MethodGet, target, headers, nil)
}

// ------------------------------------------------------------------------------
// Helper: a request to a partner's GMS with any method and body.
func (svc *service) sendPartner(ctx context.Context, partner *PartnerSystem, method, target string, headers map[string]string, body []byte) (*http.Response, []byte, error) {
	client, err := svc.partnerClient(partner)
	if err != nil {
		return nil, nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, partnerTimeout)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, method, target, bytes.NewReader(body))
	if err != nil {
		return nil, nil, err
	}
	request.SetBasicAuth(svc.cfg.Domain, partner.Secret)
	request.Header.Set(assertedIdentityHeader, `"`+svc.cfg.GMSServiceURI+`"`)
	for name, value := range headers {
		request.Header.Set(name, value)
	}
	response, err := client.Do(request)
	if err != nil {
		return nil, nil, err
	}
	defer closeQuietly(response.Body)
	raw, err := io.ReadAll(io.LimitReader(response.Body, (1<<20)+1))
	if err == nil && len(raw) > 1<<20 {
		err = errors.New("the partner GMS's answer is too large")
	}
	return response, raw, err
}

// ------------------------------------------------------------------------------
// TS 24.482 annex A.2.1.3: a request sent to this system's HTTP proxy for trusted entities, with this system's server
// credentials, that names the partner's server in Host.
type partnerProxyTransport struct {
	proxy, client, secret string
	next                  http.RoundTripper
}

func (transport partnerProxyTransport) RoundTrip(request *http.Request) (*http.Response, error) {
	proxied := request.Clone(request.Context())
	proxied.Host, proxied.URL.Host = request.URL.Host, transport.proxy
	credentials := base64.StdEncoding.EncodeToString([]byte(transport.client + ":" + transport.secret))
	proxied.Header.Set("Proxy-Authorization", "Basic "+credentials)
	return transport.next.RoundTrip(proxied)
}

// ------------------------------------------------------------------------------
// Helper: the HTTPS client for a partner's GMS, trusting the partner's CAs only (this system's own towards its proxy)
// and following no redirect (the credentials stay with that GMS).
func (svc *service) partnerClient(partner *PartnerSystem) (*http.Client, error) {
	svc.partnerDocs.mu.Lock()
	defer svc.partnerDocs.mu.Unlock()
	if client := svc.partnerDocs.client[partner.Domain]; client != nil {
		return client, nil
	}
	path := partner.CAFile
	if path == "" || svc.cfg.PartnerProxy != "" {
		path = "/config/tls/ca.crt"
	}
	roots := x509.NewCertPool()
	pem, err := os.ReadFile(path)
	if err != nil || !roots.AppendCertsFromPEM(pem) {
		return nil, fmt.Errorf("no CA certificates of the partner system %q", partner.Domain)
	}
	var transport http.RoundTripper = &http.Transport{TLSClientConfig: TLSProfile(&tls.Config{RootCAs: roots})}
	if svc.cfg.PartnerProxy != "" {
		transport = partnerProxyTransport{proxy: strings.TrimPrefix(svc.cfg.PartnerProxy, "https://"),
			client: svc.cfg.ServerClientID, secret: svc.cfg.ServerSecret, next: transport}
	}
	client := &http.Client{Transport: transport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return errors.New("redirect forbidden") }}
	if svc.partnerDocs.client == nil {
		svc.partnerDocs.client = map[string]*http.Client{}
	}
	svc.partnerDocs.client[partner.Domain] = client
	return client, nil
}

// ------------------------------------------------------------------------------
// Helper: the file of a partner's group document in the data directory.
func (svc *service) partnerDocumentPath(id string) string {
	sum := sha256.Sum256([]byte(id))
	return filepath.Join(svc.dataDir, "partner-group-"+hex.EncodeToString(sum[:16])+".json")
}

// ------------------------------------------------------------------------------
// Helper: the holder of a partner's group document, read from the data directory at first use.
func (svc *service) partnerHolder(id string) *partnerDocument {
	svc.partnerDocs.mu.Lock()
	defer svc.partnerDocs.mu.Unlock()
	if doc := svc.partnerDocs.held[id]; doc != nil {
		return doc
	}
	doc := &partnerDocument{}
	if raw, err := os.ReadFile(svc.partnerDocumentPath(id)); err != nil || json.Unmarshal(raw, doc) != nil || doc.ID != id {
		doc = &partnerDocument{ID: id}
	}
	if svc.partnerDocs.held == nil {
		svc.partnerDocs.held = map[string]*partnerDocument{}
	}
	// A client may ask for any group ID of a partner's domain: only a bounded number is remembered.
	if len(svc.partnerDocs.held) < 4096 {
		svc.partnerDocs.held[id] = doc
	}
	return doc
}

// ------------------------------------------------------------------------------
// TS 23.280 clause 10.2.7.3 steps 2 to 5: the group document of a partner's group: asked for at the partner's GMS (the
// XCAP root of the group ID routing database, TS 24.481 clause 6.2.5.3 a) and b)), changed to this system's policy
// (this system's users as members only) and stored. A stored copy is confirmed with its entity tag, and serves while
// the partner's GMS does not answer.
func (svc *service) partnerDocument(partner *PartnerSystem, id string) (*storedGroupDocument, bool) {
	doc := svc.partnerHolder(id)
	doc.mu.Lock()
	defer doc.mu.Unlock()
	if now := svc.now(); doc.checked.IsZero() || now.Sub(doc.checked) >= partnerFreshness || now.Before(doc.checked) {
		doc.checked = now
		if err := svc.fetchPartnerDocument(partner, doc); err != nil {
			svc.logEvent("partner_group_failed", map[string]any{"group": id, "partner": partner.Domain, "error": err.Error()})
			if doc.stale {
				doc.checked = time.Time{}
			}
		} else {
			doc.stale = false
		}
	}
	if len(doc.XML) == 0 {
		return nil, false
	}
	return &storedGroupDocument{ID: id, Document: documentName(id), XML: doc.XML}, true
}

// ------------------------------------------------------------------------------
// Helper: a new key of a partner's group: its members may have changed, and the stored copy is asked for again.
func (svc *service) partnerMembersChanged(id string) {
	doc := svc.partnerHolder(id)
	doc.mu.Lock()
	defer doc.mu.Unlock()
	doc.checked, doc.stale = time.Time{}, true
}

// ------------------------------------------------------------------------------
// Helper: whether the stored copy is older than the group's key, the partner's GMS not having answered since.
func (svc *service) partnerMembersStale(id string) bool {
	doc := svc.partnerHolder(id)
	doc.mu.Lock()
	defer doc.mu.Unlock()
	return doc.stale
}

// ------------------------------------------------------------------------------
// Helper: asks the partner's GMS for a group document; the caller holds doc.mu. 404 and 403 remove the stored copy.
func (svc *service) fetchPartnerDocument(partner *PartnerSystem, doc *partnerDocument) error {
	headers := map[string]string{}
	if doc.ETag != "" && len(doc.XML) > 0 {
		headers["If-None-Match"] = doc.ETag
	}
	response, raw, err := svc.askPartner(svc.ctx, partner, partner.gmsIdentity()+"/global/byGroupID/"+url.PathEscape(doc.ID), headers)
	if err != nil {
		return err
	}
	switch response.StatusCode {
	case http.StatusNotModified:
		return nil
	case http.StatusNotFound, http.StatusForbidden:
		if len(doc.XML) > 0 {
			svc.logEvent("partner_group_removed", map[string]any{"group": doc.ID, "partner": partner.Domain})
			if err := os.Remove(svc.partnerDocumentPath(doc.ID)); err != nil && !errors.Is(err, os.ErrNotExist) {
				return err
			}
		}
		doc.XML, doc.ETag = nil, ""
		return nil
	case http.StatusOK:
	default:
		return fmt.Errorf("the partner GMS answered %d", response.StatusCode)
	}
	group, err := parseGroupDocument(raw)
	if err != nil {
		return err
	}
	if group.ID != doc.ID {
		return fmt.Errorf("the partner GMS's document is of the group %q", group.ID)
	}
	adjusted, err := svc.cfg.groupDocument(PartnerSystem{Domain: svc.cfg.Domain}.members(group), true)
	if err != nil {
		return err
	}
	doc.XML, doc.ETag = adjusted, response.Header.Get("ETag")
	svc.logEvent("partner_group_stored", map[string]any{"group": doc.ID, "partner": partner.Domain})
	stored, err := json.Marshal(doc)
	if err != nil {
		return err
	}
	return writeFileAtomic(svc.partnerDocumentPath(doc.ID), stored)
}

// ------------------------------------------------------------------------------
// Helper: the group of a partner's group document.
func (svc *service) partnerGroup(partner *PartnerSystem, id string) (Group, bool) {
	doc, ok := svc.partnerDocument(partner, id)
	if !ok {
		return Group{}, false
	}
	group, err := parseGroupDocument(doc.XML)
	return group, err == nil
}

// ------------------------------------------------------------------------------
// The current GMK of a group: of this system's group the epoch this GMS generated, of a partner's group the one the
// partner's GMS gives (partnerGroupKey). The caller holds groupKeyMu,
// or partnerKeyMu for a partner's group.
func (svc *service) currentGroupKey(ctx context.Context, group Group, now uint64, lifetime time.Duration, kms func() (*http.Client, error)) (groupKeyRecord, error) {
	if partner := svc.groupPartner(group.ID); partner != nil {
		return svc.partnerGroupKey(ctx, partner, group.ID, now, kms)
	}
	return groupKeyEpoch(svc.dataDir, group, now, lifetime)
}

// ------------------------------------------------------------------------------
// TS 33.180 clause 11.1.2.2: the GMK of a partner's group from the partner's GMS: the Group Key Transport Payload
// encrypted to this GMS's URI under this system's KMS and signed by the partner's GMS under its own, opened by the key
// tool ("gktp-open") and stored. The GMK, GMK-ID and times are kept as given; this GMS then distributes them as clause
// 5.7 says. While the partner's GMS does not answer, a stored key serves until it expires.
func (svc *service) partnerGroupKey(ctx context.Context, partner *PartnerSystem, group string, now uint64, kms func() (*http.Client, error)) (groupKeyRecord, error) {
	path := groupKeyPath(svc.dataDir, group)
	var held groupKeyRecord
	if raw, err := os.ReadFile(path); err == nil && (json.Unmarshal(raw, &held) != nil || held.GroupID != group || held.ValidTo <= now) {
		held = groupKeyRecord{}
	}
	record, err := svc.fetchPartnerKey(ctx, partner, group, held, now, kms)
	if err != nil {
		svc.logEvent("partner_group_key_failed", map[string]any{"group": group, "partner": partner.Domain, "error": err.Error()})
		if held.ID == 0 || errors.Is(err, errPartnerKeyRefused) {
			return groupKeyRecord{}, err
		}
		return held, nil
	}
	if record.ID == held.ID {
		return held, nil
	}
	svc.partnerMembersChanged(group)
	raw, err := json.Marshal(record)
	if err != nil {
		return record, err
	}
	svc.logEvent("partner_group_key", map[string]any{"group": group, "partner": partner.Domain, "key_id": record.ID, "valid_from": record.ValidFrom})
	return record, writeFileAtomic(path, raw)
}

// The partner's GMS answered that this system gets no key of the group.
var errPartnerKeyRefused = errors.New("the partner GMS refused the group key")

// ------------------------------------------------------------------------------
// Helper: asks the partner's GMS for a group key other than the held one, and opens it; the held one when unchanged.
func (svc *service) fetchPartnerKey(ctx context.Context, partner *PartnerSystem, group string, held groupKeyRecord, now uint64, kms func() (*http.Client, error)) (groupKeyRecord, error) {
	if partner.KMS == "" {
		return held, errPartnerKeyRefused
	}
	query := url.Values{"group_id": {group}, "user_id": {svc.cfg.gmsIdentity()}}
	if held.ID != 0 {
		query.Set("known_document_id", strconv.FormatUint(uint64(held.ID), 10))
	}
	response, raw, err := svc.askPartner(ctx, partner, strings.TrimRight(partner.GMS, "/")+"/internal/gktp?"+query.Encode(), nil)
	if err != nil {
		return held, err
	}
	switch response.StatusCode {
	case http.StatusNotModified:
		return held, nil
	case http.StatusOK:
	case http.StatusForbidden, http.StatusNotFound, http.StatusConflict:
		return held, errPartnerKeyRefused
	default:
		return held, fmt.Errorf("the partner GMS answered %d", response.StatusCode)
	}
	var answer struct {
		Document string `json:"document"`
	}
	if err := json.Unmarshal(raw, &answer); err != nil || answer.Document == "" {
		return held, errors.New("the partner GMS gave no GKTP document")
	}
	client, err := kms()
	if err != nil {
		return held, err
	}
	input := map[string]any{"op": "gktp-open", "kms_uri": svc.cfg.Endpoints.KMS, "gms_uri": svc.cfg.gmsIdentity(),
		"sender": partner.gmsIdentity(), "sender_kms_uri": partner.KMS, "group_id": group, "document": answer.Document,
		"ntp_seconds": now + ntpUnixOffset, "key_parameter_profile": svc.cfg.Security.KeyParameterProfile}
	if code := svc.gmsKeyDocuments(ctx, client, input); code != "" {
		return held, errors.New(code)
	}
	opened, err := svc.keyTool(input)
	if err != nil {
		return held, err
	}
	record := groupKeyRecord{GroupID: group}
	if err := json.Unmarshal(opened, &record); err != nil || record.GroupID != group || record.ID == 0 || record.ID>>28 != 0 ||
		len(record.Key) != 32 || len(record.Random) != 32 || record.ValidTo <= now {
		return held, errors.New("the partner GMS's group key is not usable")
	}
	return record, nil
}
