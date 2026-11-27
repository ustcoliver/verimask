package verimask

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
)

func recordSlot(objects []Object) int {
	for i, o := range objects {
		if o.Kind == Field {
			return i
		}
	}
	return -1
}

func uniqueRecords(records []string) error {
	seen := map[string]bool{}
	for _, id := range records {
		if seen[id] {
			return fmt.Errorf("duplicate source record")
		}
		seen[id] = true
	}
	return nil
}

// RoundHistory is buyer-owned session state. Check it BEFORE signing a proposal,
// and Accept only after delivery verification. Persist it with the payment state.
// A first-field session digest identifies a fixed endorsed leaf, not a real-world
// observation re-registered with different salts or IDs. Attribute-only requests
// have no record identity and are limited to one result in a one-round session.
type RoundHistory struct {
	Version     int             `json:"version"`
	RequestHash string          `json:"request_sha256"`
	NextRound   uint64          `json:"next_round"`
	Seen        map[string]bool `json:"seen_record_digests"`
}

func historyRequest(r RoundRequest) (string, error) {
	// Counts and the previous payment anchor vary by round; session, roots,
	// object order, parameters and circuit configurations must remain fixed.
	r.Round, r.Records, r.PaymentAnchor = 0, 0, nil
	b, err := json.Marshal(r)
	if err != nil {
		return "", err
	}
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:]), nil
}

func (h *RoundHistory) Check(v *VerifiedRound) error {
	if h == nil || v == nil {
		return fmt.Errorf("missing verified round or buyer history")
	}
	if err := v.request.Validate(); err != nil {
		return err
	}
	if slot := recordSlot(v.request.RO.Objects); slot < 0 {
		if v.request.Round != 1 {
			return fmt.Errorf("attribute-only requests require a one-round session")
		}
	} else if len(v.records) != v.request.Records {
		return fmt.Errorf("missing verified record identities")
	}
	if err := uniqueRecords(v.records); err != nil {
		return err
	}
	requestHash, err := historyRequest(v.request)
	if err != nil {
		return err
	}
	if h.Version == 0 {
		if h.RequestHash != "" || h.NextRound != 0 || len(h.Seen) != 0 || v.request.Round != 1 {
			return fmt.Errorf("history must start at round one")
		}
	} else if h.Version != 1 || h.RequestHash != requestHash || h.NextRound != v.request.Round || h.Seen == nil {
		return fmt.Errorf("buyer history session/configuration/order differs")
	}
	for _, id := range v.records {
		if h.Seen[id] {
			return fmt.Errorf("source record already delivered in this session")
		}
	}
	return nil
}

// Accept records a completed delivery. Rejected proposals never advance state.
func (h *RoundHistory) Accept(v *VerifiedRound) error {
	if err := h.Check(v); err != nil {
		return err
	}
	if h.Version == 0 {
		h.RequestHash, _ = historyRequest(v.request)
		h.Version, h.Seen = 1, map[string]bool{}
	}
	for _, id := range v.records {
		h.Seen[id] = true
	}
	h.NextRound = v.request.Round + 1
	return nil
}
