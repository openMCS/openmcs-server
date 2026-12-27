//
// OpenMCS Licence Information : AGPL-3.0-or-later
//

// Temporary MCS groups of groups of two systems: the group regroup check, notification and tear down between the GMS
// forming the temporary group and the partner's GMS owning a constituent group.
//
// Specifications: TS 24.481 V19.3.0 (Rel-19) clauses 6.2.5, 6.3.14.3, 6.3.15.3, 7.3.4.4 and 7.3.4.5.
package common

import (
	"encoding/xml"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"
)

// How long a partner may take to create a temporary group after its notification, and how often its existence is then
// confirmed.
const (
	partnerFormationTime = 30 * time.Second
	partnerMarkInterval  = 10 * time.Second
)

// ------------------------------------------------------------------------------
// The marks a partner's temporary groups left on groups of this system: when each is next confirmed.
type partnerMarks struct {
	mu   sync.Mutex
	next map[string]time.Time // by temporary group ID
}

// ------------------------------------------------------------------------------
// TS 24.481 clauses 7.3.4.4 and 7.3.4.5: a GMOP document requesting a group regroup check or notification.
type gmopRegroupStepDocument struct {
	XMLName xml.Name `xml:"urn:3gpp:ns:mcpttGMOP:1.0 document"`
	Request struct {
		Check        *gmopRegroupStep `xml:"urn:3gpp:ns:mcpttGMOP:1.0 group-regroup-check"`
		Notification *gmopRegroupStep `xml:"urn:3gpp:ns:mcpttGMOP:1.0 group-regroup-notification"`
	} `xml:"urn:3gpp:ns:mcpttGMOP:1.0 request"`
}

// ------------------------------------------------------------------------------
// The <on-network-regrouped> element of a check or notification.
type gmopRegroupStep struct {
	Regrouped regroupedXML
}

// The node selector of clause 6.3.14.3.1 step d 1 A ii: the <on-network-regrouped> element of a temporary group.
var regroupedSelector = regexp.MustCompile(`^(?:[\w.-]+:)?group/(?:[\w.-]+:)?list-service/(?:[\w.-]+:)?on-network-regrouped` +
	`\[@temporary-MCPTT-group-ID=(?:"([^"]+)"|'([^']+)')\]$`)

// ------------------------------------------------------------------------------
// Helper: the temporary group ID a node selector names; empty for any other selector.
func regroupedSelectorTGI(selector string) string {
	if match := regroupedSelector.FindStringSubmatch(selector); match != nil {
		return match[1] + match[2]
	}
	return ""
}

// ------------------------------------------------------------------------------
// Helper: whether a partner system has to do with a group of this system: it has members there, or, of a temporary
// group, a constituent group or members of one.
func (svc *service) sharedWith(partner *PartnerSystem, group Group) bool {
	return len(partner.members(svc.keyGroup(group)).Members) > 0 ||
		slices.ContainsFunc(group.TemporaryConstituents, func(id string) bool { return svc.groupPartner(id) == partner })
}

// ------------------------------------------------------------------------------
// TS 24.481 clauses 6.3.14.3.1 and 6.3.15.3.1: one step at the partner's GMS owning a constituent group: kind is
// "check", "notification" or "delete". Its HTTP status; 504 without an answer.
func (svc *service) partnerRegroupStep(partner *PartnerSystem, kind, group string, mark *TemporaryRegroup) int {
	target := partner.gmsIdentity() + "/global/byGroupID/" + url.PathEscape(group) + "/~~/group/list-service/" +
		url.PathEscape(`mcpttgi:on-network-regrouped[@temporary-MCPTT-group-ID="`+mark.TGI+`"]`) +
		"?xmlns(mcpttgi=" + url.QueryEscape("urn:3gpp:ns:mcpttGroupInfo:1.0") + ")"
	method, headers := http.MethodDelete, map[string]string{}
	var body []byte
	if kind != "delete" {
		step := &gmopRegroupStep{Regrouped: regroupedElement(mark)}
		var document gmopRegroupStepDocument
		if kind == "check" {
			document.Request.Check = step
		} else {
			document.Request.Notification = step
		}
		raw, err := xml.Marshal(document)
		if err != nil {
			return http.StatusInternalServerError
		}
		method, body = http.MethodPost, append([]byte(xml.Header), raw...)
		headers["Content-Type"] = gmopMIME
	}
	response, _, err := svc.sendPartner(svc.ctx, partner, method, target, headers, body)
	if err != nil {
		svc.logEvent("partner_regroup_failed", map[string]any{"group": group, "temporary_group_id": mark.TGI,
			"partner": partner.Domain, "step": kind, "error": err.Error()})
		return http.StatusGatewayTimeout
	}
	return response.StatusCode
}

// ------------------------------------------------------------------------------
// TS 24.481 clause 6.3.14.3.2: a group regroup check or notification of a partner's GMS for a group of this system. 403
// (Forbidden) for a sender that is no partner (step a 3), and for a request that is not acceptable (step a 4): without
// mutual aid, for a temporary group or a requestor of another system, or for a group that is not a constituent.
func (svc *service) partnerRegroupRequest(writer http.ResponseWriter, request *http.Request) {
	id, partner := request.PathValue("group"), svc.partnerGMS(request)
	result := map[string]any{"group": id, "status": http.StatusForbidden}
	defer func() { svc.logEvent("partner_regroup_request", result) }()
	refuse := func(reason string) {
		result["reason"] = reason
		writeJSON(writer, http.StatusForbidden, map[string]string{"error": "forbidden"})
	}
	if partner == nil {
		refuse("not a partner's GMS")
		return
	}
	result["partner"] = partner.Domain
	raw, err := io.ReadAll(http.MaxBytesReader(writer, request.Body, 64<<10))
	var document gmopRegroupStepDocument
	if err != nil || !strings.EqualFold(mediaType(request.Header.Get("Content-Type")), gmopMIME) ||
		gmopDocumentSchema.validate(raw) != nil || xml.Unmarshal(raw, &document) != nil ||
		(document.Request.Check == nil) == (document.Request.Notification == nil) {
		refuse("no group regroup check or notification")
		return
	}
	kind, step := "check", document.Request.Check
	if step == nil {
		kind, step = "notification", document.Request.Notification
	}
	mark := step.Regrouped.mark()
	result["step"], result["temporary_group_id"], result["requestor"] = kind, mark.TGI, mark.Requestor
	of := func(id string) bool { return validSIPIdentity(id) && svc.cfg.partnerOf(id) == partner }
	switch {
	case mark.TGI != regroupedSelectorTGI(request.PathValue("selector")) || !of(mark.TGI) || !of(mark.Requestor):
		refuse("a temporary group or a requestor of another system")
		return
	case svc.cfg.partnerOf(id) != nil || !slices.Contains(mark.Constituents, id):
		refuse("not a constituent group of this system")
		return
	case partner.MutualAid == "" || partner.MutualAid == "none":
		refuse("no mutual aid")
		return
	}
	if group, ok := svc.group(id); partner.MutualAid == "trusted" && (!ok || !svc.sharedWith(partner, group)) {
		refuse("a group not shared with the partner")
		return
	}
	if kind == "notification" {
		svc.partnerMarks.expect(mark.TGI, svc.now().Add(partnerFormationTime))
	}
	status := svc.localRegroupStep(kind, id, mark)
	if status == http.StatusNotFound {
		status = http.StatusForbidden // the partner learns nothing about which groups there are
	}
	result["status"] = status
	writeJSON(writer, status, map[string]string{})
}

// ------------------------------------------------------------------------------
// TS 24.481 clause 6.3.15.3.2: a partner's GMS removes the mark of its own temporary group.
func (svc *service) partnerRegroupDelete(writer http.ResponseWriter, partner *PartnerSystem, id, selector string) {
	tgi, status := regroupedSelectorTGI(selector), http.StatusForbidden
	if svc.cfg.partnerOf(tgi) == partner && svc.cfg.partnerOf(id) == nil {
		status = svc.localRegroupStep("delete", id, &TemporaryRegroup{TGI: tgi})
	}
	svc.logEvent("partner_regroup_request", map[string]any{"group": id, "partner": partner.Domain, "step": "delete",
		"temporary_group_id": tgi, "status": status})
	writeJSON(writer, status, map[string]string{})
}

// ------------------------------------------------------------------------------
// Helper: whether a mark is due to be confirmed, from the time given at its notification on.
func (marks *partnerMarks) due(tgi string, now time.Time) bool {
	marks.mu.Lock()
	defer marks.mu.Unlock()
	if marks.next == nil {
		marks.next = map[string]time.Time{}
	}
	if now.Before(marks.next[tgi]) {
		return false
	}
	marks.next[tgi] = now.Add(partnerMarkInterval)
	return true
}

// ------------------------------------------------------------------------------
// Helper: sets when a mark is confirmed next.
func (marks *partnerMarks) expect(tgi string, at time.Time) {
	marks.mu.Lock()
	defer marks.mu.Unlock()
	if marks.next == nil {
		marks.next = map[string]time.Time{}
	}
	marks.next[tgi] = at
}

// ------------------------------------------------------------------------------
// A mark whose removal the partner could not send (this GMS did not answer it) would keep the group regrouped: when the
// partner's GMS answers that it has no such temporary group, the mark is removed.
func (svc *service) supervisePartnerMark(group, tgi string) {
	partner := svc.groupPartner(tgi)
	if partner == nil || !svc.partnerMarks.due(tgi, svc.now()) {
		return
	}
	go func() {
		response, _, err := svc.askPartner(svc.ctx, partner, partner.gmsIdentity()+"/global/byGroupID/"+url.PathEscape(tgi), nil)
		if err != nil || response.StatusCode != http.StatusNotFound {
			return
		}
		status := svc.localRegroupStep("delete", group, &TemporaryRegroup{TGI: tgi})
		svc.logEvent("partner_regroup_ended", map[string]any{"group": group, "partner": partner.Domain, "temporary_group_id": tgi, "status": status})
	}()
}
