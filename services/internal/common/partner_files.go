//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// The files of MCData file distribution between the content servers of interconnected systems (reference point
// MCData-FD-6, TS 23.282 clause 6.6.3.1.4). A user of this system gets a link to this content server for a file held by a
// partner's; at the first download this server fetches the file from the partner's content server and keeps a copy, which
// goes when the file does. TS 24.282 has no procedure for it: these requests are this product's own, authenticated like
// those between the GMSs (partner_groups.go).
//
//	GET    /partner/files/{id}          the description of a file held here (partnerFileDescription)
//	GET    /partner/files/{id}/payload  its content
//	DELETE /partner/files/{id}          the file {id} of the asking partner is gone; or the partner, which controlled the
//	                                    distribution of a file held here to a group of its own, has ended it
//
// Specifications: TS 23.282 V19.10.0 (Rel-19), TS 24.282 V19.7.0 (Rel-19), TS 33.180 V19.4.0 (Rel-19).
package common

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"
)

const (
	// The longest transfer of a file between two content servers.
	partnerFileTimeout = 5 * time.Minute
	// How often this server asks whether the files it has copies of still exist: a partner that could not be reached when
	// a file went tells nobody.
	partnerFileCheck = 10 * time.Minute
)

// Why a file of a partner's content server cannot be given.
var (
	errPartnerFileGone        = errors.New("the partner has no such file")
	errPartnerFileUnavailable = errors.New("the partner's content server cannot be reached")
)

// ------------------------------------------------------------------------------
// Helper: what a content server tells a partner's about a file.
type partnerFileDescription struct {
	Name        string `json:"name"`
	Size        int64  `json:"size"`
	ContentType string `json:"content_type,omitempty"`
	Owner       string `json:"owner"`
	Group       string `json:"group,omitempty"`
	// The file is a copy of the asking server's own file of this identifier, which it uses instead.
	Original string `json:"original,omitempty"`
}

// ------------------------------------------------------------------------------
// Helper: the identifier here of a file of a partner's content server: always the same, so that a file sent to several
// users of this system is fetched once.
func partnerFileID(domain, id string) string {
	sum := sha256.Sum256([]byte(strings.ToLower(domain) + "\n" + id))
	return base64.RawURLEncoding.EncodeToString(sum[:])[:32]
}

// ------------------------------------------------------------------------------
// Helper: the link users of this system download a stored file with.
func (svc *service) fileLocation(file StoredFile) string {
	return strings.TrimSuffix(svc.cfg.Endpoints.Content, "/") + "/mcdata/files/" + file.ID + "/" + url.PathEscape(file.Name)
}

// ------------------------------------------------------------------------------
// Helper: writes the description of a stored file.
func (svc *service) saveStoredFile(file StoredFile) error {
	raw, err := json.Marshal(file)
	if err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(svc.fileDir(file.ID), "meta.json"), raw)
}

// ------------------------------------------------------------------------------
// Helper: a request to a partner's content server; the caller closes the body. Only the address in the configuration is
// used, never one of a message.
func (svc *service) askPartnerFile(ctx context.Context, partner *PartnerSystem, method, id string) (*http.Response, error) {
	if partner == nil || partner.ContentServer == "" {
		return nil, errPartnerFileUnavailable
	}
	client, err := svc.partnerClient(partner)
	if err != nil {
		return nil, err
	}
	request, err := http.NewRequestWithContext(ctx, method, strings.TrimSuffix(partner.ContentServer, "/")+"/partner/files/"+id, nil)
	if err != nil {
		return nil, err
	}
	request.SetBasicAuth(svc.cfg.Domain, partner.Secret)
	response, err := client.Do(request)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", errPartnerFileUnavailable, err)
	}
	switch response.StatusCode {
	case http.StatusOK:
		return response, nil
	case http.StatusNotFound:
		err = errPartnerFileGone
	default:
		err = fmt.Errorf("%w: status %d", errPartnerFileUnavailable, response.StatusCode)
	}
	closeQuietly(response.Body)
	return nil, err
}

// ------------------------------------------------------------------------------
// Helper: what a partner's content server says about a file.
func (svc *service) describePartnerFile(partner *PartnerSystem, id string) (partnerFileDescription, error) {
	ctx, cancel := context.WithTimeout(svc.ctx, partnerTimeout)
	defer cancel()
	var described partnerFileDescription
	response, err := svc.askPartnerFile(ctx, partner, http.MethodGet, id)
	if err != nil {
		return described, err
	}
	defer closeQuietly(response.Body)
	if err := json.NewDecoder(io.LimitReader(response.Body, 64*1024)).Decode(&described); err != nil {
		return described, fmt.Errorf("%w: %w", errPartnerFileUnavailable, err)
	}
	return described, nil
}

// ------------------------------------------------------------------------------
// POST /internal/partner-files: the MCData server of this system received an FD request of a partner system: the link of
// the file for its own users. The file itself is fetched at the first download (partnerPayload). A file of this system that
// comes back from the partner controlling the group has its first link again.
func (svc *service) registerPartnerFile(writer http.ResponseWriter, request *http.Request) {
	if !svc.requireInternal(writer, request) {
		return
	}
	var asked struct {
		Partner string `json:"partner"`
		URL     string `json:"url"`
	}
	if err := json.NewDecoder(io.LimitReader(request.Body, 64*1024)).Decode(&asked); err != nil {
		writeJSON(writer, http.StatusBadRequest, map[string]string{"error": "malformed request"})
		return
	}
	partner := svc.cfg.partnerByDomain(asked.Partner)
	link, err := url.Parse(asked.URL)
	if partner == nil || err != nil {
		writeJSON(writer, http.StatusBadRequest, map[string]string{"error": "unknown partner or malformed URL"})
		return
	}
	id, name := path.Base(path.Dir(link.Path)), path.Base(link.Path)
	if !validFileID(id) {
		writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
		return
	}
	answer := func(file StoredFile) {
		writeJSON(writer, http.StatusOK, map[string]any{"location": svc.fileLocation(file), "size": file.Size})
	}
	described, err := svc.describePartnerFile(partner, id)
	switch {
	case errors.Is(err, errPartnerFileGone):
		writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
		return
	case err != nil:
		slog.Warn("partner file", "partner", partner.Domain, "error", err)
		writeJSON(writer, http.StatusBadGateway, map[string]string{"error": "partner content server unavailable"})
		return
	}
	if described.Original != "" {
		own, err := svc.storedFile(described.Original)
		if err != nil || own.Partner != "" || own.Name != name || !slices.Contains(own.Shared, strings.ToLower(partner.Domain)) {
			writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
			return
		}
		answer(own)
		return
	}
	// A partner speaks for its own users: a one-to-one file is of one of them, the reception rules here rest on it.
	if described.Name != name || filepath.Base(name) != name || described.Size < 0 ||
		(described.Group == "" && !strings.EqualFold(uriDomain(described.Owner), partner.Domain)) {
		writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
		return
	}
	svc.filesMu.Lock()
	defer svc.filesMu.Unlock()
	file, err := svc.storedFile(partnerFileID(partner.Domain, id))
	if err != nil {
		file = StoredFile{ID: partnerFileID(partner.Domain, id), Name: described.Name, Size: described.Size,
			ContentType: described.ContentType, Owner: described.Owner, Group: described.Group, Uploaded: svc.now().Unix(),
			Partner: strings.ToLower(partner.Domain), PartnerID: id}
		if err = os.MkdirAll(svc.fileDir(file.ID), 0o700); err == nil {
			err = svc.saveStoredFile(file)
		}
		if err != nil {
			writeJSON(writer, http.StatusInternalServerError, map[string]string{"error": "storage unavailable"})
			return
		}
	}
	answer(file)
}

// ------------------------------------------------------------------------------
// Helper: one file being fetched, and how many wait for it.
type fileFetch struct {
	mu    sync.Mutex
	users int
}

// ------------------------------------------------------------------------------
// Helper: the lock of one file while it is fetched.
func (svc *service) fetching(id string) func() {
	svc.filesMu.Lock()
	if svc.fetches == nil {
		svc.fetches = map[string]*fileFetch{}
	}
	fetch := svc.fetches[id]
	if fetch == nil {
		fetch = &fileFetch{}
		svc.fetches[id] = fetch
	}
	fetch.users++
	svc.filesMu.Unlock()
	fetch.mu.Lock()
	return func() {
		fetch.mu.Unlock()
		svc.filesMu.Lock()
		if fetch.users--; fetch.users == 0 {
			delete(svc.fetches, id)
		}
		svc.filesMu.Unlock()
	}
}

// ------------------------------------------------------------------------------
// Makes sure the content of a stored file is here: a file of a partner is fetched at its first download, and before each
// later one the partner is asked whether it still exists (errPartnerFileGone, and the copy goes); while the partner
// cannot be reached the copy serves.
func (svc *service) partnerPayload(ctx context.Context, file StoredFile) error {
	if file.Partner == "" {
		return nil
	}
	defer svc.fetching(file.ID)()
	partner := svc.cfg.partnerByDomain(file.Partner)
	payload := filepath.Join(svc.fileDir(file.ID), "payload")
	if _, err := os.Stat(payload); err == nil {
		if _, err := svc.describePartnerFile(partner, file.PartnerID); errors.Is(err, errPartnerFileGone) {
			svc.dropFile(file, file.Partner)
			return err
		}
		return nil
	}
	ctx, cancel := context.WithTimeout(ctx, partnerFileTimeout)
	defer cancel()
	response, err := svc.askPartnerFile(ctx, partner, http.MethodGet, file.PartnerID+"/payload")
	if errors.Is(err, errPartnerFileGone) {
		svc.dropFile(file, file.Partner)
	}
	if err != nil {
		return err
	}
	defer closeQuietly(response.Body)
	if limit := svc.partnerFileLimit(); file.Size > limit {
		return fmt.Errorf("%w: a file of %d bytes is above the limit", errPartnerFileUnavailable, file.Size)
	}
	partial := payload + ".partial"
	handle, err := os.OpenFile(partial, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	written, err := io.Copy(handle, io.LimitReader(response.Body, file.Size+1))
	if closeErr := handle.Close(); err == nil {
		err = closeErr
	}
	if err == nil && written != file.Size {
		err = fmt.Errorf("%w: %d bytes of a file of %d", errPartnerFileUnavailable, written, file.Size)
	}
	if err == nil {
		err = os.Rename(partial, payload)
	}
	if err != nil {
		_ = os.Remove(partial)
		return err
	}
	slog.Info("partner file fetched", "partner", file.Partner, "id", file.ID, "bytes", written)
	return nil
}

// ------------------------------------------------------------------------------
// TS 24.282 clause 11.1 step 6: the largest file taken from a partner: that of this system's service configuration.
func (svc *service) partnerFileLimit() int64 { return svc.uploadLimit(fileUploadInfo{}) }

// ------------------------------------------------------------------------------
// Removes a stored file and tells the partners that know it: those that have a copy, and, for a file of a group of this
// system, the one that holds the original (TS 24.282 clause 12.4.2.2, the availability of a distribution controlled here
// has ended). from: the partner that told of it, not told again.
func (svc *service) dropFile(file StoredFile, from string) {
	if err := os.RemoveAll(svc.fileDir(file.ID)); err != nil {
		slog.Warn("stored file not removed", "id", file.ID, "error", err)
	}
	tell := func(domain, id string) {
		if partner := svc.cfg.partnerByDomain(domain); partner != nil && !strings.EqualFold(domain, from) {
			go svc.tellFileGone(partner, id)
		}
	}
	for _, domain := range file.Shared {
		tell(domain, file.ID)
	}
	if file.Partner != "" && file.Group != "" && svc.cfg.partnerOf(file.Group) == nil {
		tell(file.Partner, file.PartnerID)
	}
}

// ------------------------------------------------------------------------------
// Helper: tells a partner's content server that a file is gone, three times at most: it finds out itself at the next
// download (partnerPayload) or check (checkPartnerFiles).
func (svc *service) tellFileGone(partner *PartnerSystem, id string) {
	for _, pause := range []time.Duration{0, 2 * time.Second, 10 * time.Second} {
		select {
		case <-svc.ctx.Done():
			return
		case <-time.After(pause):
		}
		ctx, cancel := context.WithTimeout(svc.ctx, partnerTimeout)
		response, err := svc.askPartnerFile(ctx, partner, http.MethodDelete, id)
		cancel()
		if err == nil {
			closeQuietly(response.Body)
		}
		if err == nil || errors.Is(err, errPartnerFileGone) {
			return
		}
		slog.Warn("partner not told of a removed file", "partner", partner.Domain, "error", err)
	}
}

// ------------------------------------------------------------------------------
// Removes the copies of the files that their partners no longer have.
func (svc *service) checkPartnerFiles(time.Time) {
	entries, err := os.ReadDir(filepath.Join(svc.dataDir, "files"))
	if err != nil {
		return
	}
	for _, entry := range entries {
		file, err := svc.storedFile(entry.Name())
		if err != nil || file.Partner == "" {
			continue
		}
		partner := svc.cfg.partnerByDomain(file.Partner)
		if partner == nil { // no longer a partner
			svc.dropFile(file, file.Partner)
			continue
		}
		if _, err := svc.describePartnerFile(partner, file.PartnerID); errors.Is(err, errPartnerFileGone) {
			svc.dropFile(file, file.Partner)
		}
	}
}

// ------------------------------------------------------------------------------
// Helper: the partner whose content server sent a request, by the credentials both systems share; nil, and the request is
// answered, for any other.
func (svc *service) partnerContentServer(writer http.ResponseWriter, request *http.Request) *PartnerSystem {
	username, password, basic := request.BasicAuth()
	if partner := svc.cfg.partnerByDomain(username); basic && partner != nil && partner.ContentServer != "" &&
		partner.Secret != "" && secureEqual(password, partner.Secret) {
		return partner
	}
	writeJSON(writer, http.StatusUnauthorized, map[string]string{"error": "unauthorized"})
	return nil
}

// ------------------------------------------------------------------------------
// Helper: a file held here that a partner may have: one sent to a user, whose identifier only the recipient's system
// learns, or one of a group with members of the partner or of the partner's own.
func (svc *service) fileForPartner(partner *PartnerSystem, id string) (StoredFile, bool) {
	file, err := svc.storedFile(id)
	if err != nil || strings.EqualFold(file.Partner, partner.Domain) {
		return StoredFile{}, false
	}
	if file.Group == "" {
		return file, file.Partner == ""
	}
	if svc.cfg.partnerOf(file.Group) == nil {
		group, ok := svc.currentGroup(file.Group)
		shared := partner.members(group)
		return file, ok && (svc.sharedWith(partner, group) || (shared.MCData != nil && len(shared.MCData.Members) > 0))
	}
	return file, strings.EqualFold(uriDomain(file.Group), partner.Domain)
}

// ------------------------------------------------------------------------------
// GET /partner/files/{id}: the description of a file for a partner's content server, which is told when the file goes.
func (svc *service) describeFileForPartner(writer http.ResponseWriter, request *http.Request) {
	partner := svc.partnerContentServer(writer, request)
	if partner == nil {
		return
	}
	svc.filesMu.Lock()
	defer svc.filesMu.Unlock()
	if copied, err := svc.storedFile(request.PathValue("id")); err == nil && strings.EqualFold(copied.Partner, partner.Domain) {
		writeJSON(writer, http.StatusOK, partnerFileDescription{Name: copied.Name, Size: copied.Size, Owner: copied.Owner,
			Group: copied.Group, Original: copied.PartnerID})
		return
	}
	file, ok := svc.fileForPartner(partner, request.PathValue("id"))
	if !ok {
		writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
		return
	}
	if domain := strings.ToLower(partner.Domain); !slices.Contains(file.Shared, domain) {
		file.Shared = append(file.Shared, domain)
		if err := svc.saveStoredFile(file); err != nil {
			writeJSON(writer, http.StatusInternalServerError, map[string]string{"error": "storage unavailable"})
			return
		}
	}
	writeJSON(writer, http.StatusOK, partnerFileDescription{Name: file.Name, Size: file.Size, ContentType: file.ContentType,
		Owner: file.Owner, Group: file.Group})
}

// ------------------------------------------------------------------------------
// GET /partner/files/{id}/payload: the content of a file for a partner's content server.
func (svc *service) sendFileToPartner(writer http.ResponseWriter, request *http.Request) {
	partner := svc.partnerContentServer(writer, request)
	if partner == nil {
		return
	}
	file, ok := svc.fileForPartner(partner, request.PathValue("id"))
	if !ok {
		writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
		return
	}
	svc.sendFile(writer, request, file)
}

// ------------------------------------------------------------------------------
// DELETE /partner/files/{id}: a partner's content server tells that a file is gone: its own, of which this server may have
// a copy; or one held here for a group of the partner, which controlled its distribution.
func (svc *service) fileGone(writer http.ResponseWriter, request *http.Request) {
	partner := svc.partnerContentServer(writer, request)
	if partner == nil {
		return
	}
	id := request.PathValue("id")
	file, err := svc.storedFile(partnerFileID(partner.Domain, id))
	if err != nil {
		file, err = svc.storedFile(id)
		if err == nil && (file.Partner != "" || file.Group == "" || !strings.EqualFold(uriDomain(file.Group), partner.Domain)) {
			err = os.ErrNotExist
		}
	}
	if err != nil {
		writeJSON(writer, http.StatusNotFound, map[string]string{"error": "not_found"})
		return
	}
	svc.dropFile(file, partner.Domain)
	slog.Info("file removed for a partner", "partner", partner.Domain, "id", file.ID)
	writeJSON(writer, http.StatusOK, map[string]string{"status": "deleted"})
}
