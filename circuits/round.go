package verimask

import (
	"bytes"
	"encoding/json"
	"fmt"
	pay "github.com/ustcoliver/verimask/payment"
	"io"
	"math/big"
	"os"
	"path/filepath"

	"github.com/consensys/gnark/frontend"
)

// This is a public file format, not a change to the version-2 circuits.
const RoundFormatVersion = 1
const tagDeliveryData uint64 = 0x564d0100

type RoundRequest struct {
	SID              *big.Int       `json:"sid"`
	Tau              *big.Int       `json:"tau"`
	Round            uint64         `json:"round"`
	Records          int            `json:"records"`
	CH               []CHConfig     `json:"ch"`
	Parameters       []CHParameters `json:"parameters"`
	RO               ROConfig       `json:"ro"`
	Roots            []*big.Int     `json:"roots"`
	PaymentAlgorithm pay.Algorithm  `json:"payment_algorithm"`
	PaymentAnchor    *big.Int       `json:"payment_anchor"`
}

func (r RoundRequest) Validate() error {
	if r.Round < 1 || r.Round > MaxPaymentRounds {
		return fmt.Errorf("round must be in 1..%d", MaxPaymentRounds)
	}
	if e := r.PaymentAlgorithm.Validate(); e != nil {
		return e
	}
	if _, e := paymentToken(r.PaymentAnchor); e != nil {
		return e
	}
	if r.Records < 1 || r.Records > 1024 || len(r.CH) != len(r.RO.Objects) || len(r.Parameters) != len(r.CH) || len(r.Roots) != r.RO.Roots {
		return fmt.Errorf("invalid round request shape")
	}
	if err := r.RO.Validate(); err != nil {
		return err
	}
	if recordSlot(r.RO.Objects) < 0 && r.Records != 1 {
		return fmt.Errorf("attribute-only requests have one result, not multiple records")
	}
	for _, n := range append([]*big.Int{r.SID, r.Tau}, r.Roots...) {
		if _, err := canonicalVariable(n); err != nil {
			return err
		}
	}
	for i, cfg := range r.CH {
		if cfg.Schema != r.RO.IMT.Schema || cfg.Object != r.RO.Objects[i] {
			return fmt.Errorf("CH/RO object mapping differs")
		}
		c, err := NewCH(cfg)
		if err != nil {
			return err
		}
		if err = assignParameters(c, r.Parameters[i]); err != nil {
			return err
		}
	}
	return nil
}

type PublicProofEntry struct {
	Index uint64              `json:"index"`
	Files map[string]Artifact `json:"files"`
}
type RecordProofs struct {
	Index uint64              `json:"index"`
	CH    []PublicProofEntry  `json:"ch"`
	RO    map[string]Artifact `json:"ro"`
}
type RoundProposal struct {
	Version  int                 `json:"version"`
	SID      *big.Int            `json:"sid"`
	Tau      *big.Int            `json:"tau"`
	Round    uint64              `json:"round"`
	DataHash *big.Int            `json:"data_hash"`
	Records  []RecordProofs      `json:"records"`
	PC       map[string]Artifact `json:"pc"`
}
type DeliveredObject struct {
	Index   uint64   `json:"index"`
	Output  []Value  `json:"output"`
	Opening *big.Int `json:"opening"`
}
type DeliveredRecord struct {
	Index   uint64            `json:"index"`
	Objects []DeliveredObject `json:"objects"`
}
type RoundDelivery struct {
	Version int               `json:"version"`
	SID     *big.Int          `json:"sid"`
	Tau     *big.Int          `json:"tau"`
	Round   uint64            `json:"round"`
	Records []DeliveredRecord `json:"records"`
}

// SaveRoundProposal exports public proofs only. Delivery is sent separately,
// after the buyer has checked the proposal. All inputs are seller-side here.
func SaveRoundProposal(directory string, r RoundRequest, delivery RoundDelivery, ch [][]*Proof, ro []*Proof, pc *Proof) error {
	h, err := DeliveryDataHash(r, delivery)
	if err != nil {
		return err
	}
	if len(ch) != r.Records || len(ro) != r.Records || pc == nil {
		return fmt.Errorf("seller proof coverage differs")
	}
	for _, row := range ch {
		if len(row) != len(r.CH) {
			return fmt.Errorf("seller CH coverage differs")
		}
		for _, proof := range row {
			if proof == nil {
				return fmt.Errorf("missing seller CH proof")
			}
		}
	}
	for _, proof := range ro {
		if proof == nil {
			return fmt.Errorf("missing seller RO proof")
		}
	}
	if err = os.Mkdir(directory, 0700); err != nil {
		return err
	}
	p := RoundProposal{Version: RoundFormatVersion, SID: r.SID, Tau: r.Tau, Round: r.Round, DataHash: h}
	p.PC, err = pc.SavePublic(filepath.Join(directory, "pc"))
	if err != nil {
		return err
	}
	for row := range ch {
		rec := RecordProofs{Index: uint64(row)}
		rec.RO, err = ro[row].SavePublic(filepath.Join(directory, fmt.Sprintf("ro-%06d", row)))
		if err != nil {
			return err
		}
		for slot, proof := range ch[row] {
			index := uint64(row*len(r.CH) + slot)
			files, e := proof.SavePublic(filepath.Join(directory, fmt.Sprintf("ch-%06d", index)))
			if e != nil {
				return e
			}
			rec.CH = append(rec.CH, PublicProofEntry{Index: index, Files: files})
		}
		p.Records = append(p.Records, rec)
	}
	return writeJSON(filepath.Join(directory, "proposal.json"), p)
}

func checkRoundContext(version int, sid, tau *big.Int, round uint64, r RoundRequest) error {
	if version != RoundFormatVersion || round != r.Round {
		return fmt.Errorf("round version/number differs")
	}
	if err := compareVariables(sid, r.SID); err != nil {
		return fmt.Errorf("session differs: %w", err)
	}
	if err := compareVariables(tau, r.Tau); err != nil {
		return fmt.Errorf("session challenge differs: %w", err)
	}
	return nil
}

// DeliveryDataHash hashes the ordered business outputs, with fixed object
// descriptions, record/object counts, indexes and output arity. Condition-only
// slots encode zero values (bottom); intervals encode two values. Openings are
// checked separately against each proven commitment and are not business data.
func DeliveryDataHash(r RoundRequest, d RoundDelivery) (*big.Int, error) {
	if err := r.Validate(); err != nil {
		return nil, err
	}
	if err := checkRoundContext(d.Version, d.SID, d.Tau, d.Round, r); err != nil {
		return nil, err
	}
	if len(d.Records) != r.Records {
		return nil, fmt.Errorf("delivered record count differs")
	}
	words := []*big.Int{Int(RoundFormatVersion), Int(EncodingVersion), Int(uint64(r.Records)), Int(uint64(len(r.CH)))}
	for row, rec := range d.Records {
		if rec.Index != uint64(row) || len(rec.Objects) != len(r.CH) {
			return nil, fmt.Errorf("delivered record order/object coverage differs")
		}
		words = append(words, Int(uint64(row)))
		for slot, cfg := range r.CH {
			obj := rec.Objects[slot]
			index := uint64(row*len(r.CH) + slot)
			if obj.Index != index {
				return nil, fmt.Errorf("delivered object order differs")
			}
			n := 1
			if cfg.Mask == ConditionOnly {
				n = 0
			}
			if cfg.Mask == Interval {
				n = 2
			}
			if len(obj.Output) != n {
				return nil, fmt.Errorf("delivered output arity differs")
			}
			words = append(words, Int(index), compactMeta(cfg.Schema, cfg.Object, uint64(cfg.Mask)), Int(uint64(n)))
			for _, value := range obj.Output {
				a, err := cfg.Object.Assignment(value)
				if err != nil {
					return nil, err
				}
				packed, err := compactPackNative(a, valueWidths(cfg.Object))
				if err != nil {
					return nil, err
				}
				words = append(words, packed...)
			}
		}
	}
	return Hash(tagDeliveryData, words...)
}

// VerifiedRound is an immutable snapshot of the checked request, advertised
// data hash and proven output commitments. It does not authenticate a seller.
type VerifiedRound struct {
	request     RoundRequest
	dataHash    *big.Int
	commitments []*big.Int
	records     []string // Session digests of the first requested field; never output values.
}

func expectedVerifier(v *PublicVerifier, shape frontend.Circuit) error {
	d, err := descriptor(shape)
	if err != nil || v == nil || v.descriptor != d {
		return fmt.Errorf("round verifier configuration differs")
	}
	return nil
}

// VerifyRound requires every CH, one RO per record and the single-step PC. No
// filenames or key paths are accepted from the proposal. Keys and request are
// independently trusted by the buyer; all proof public inputs are read afresh.
func VerifyRound(directory string, request RoundRequest, ch []*PublicVerifier, ro, pc *PublicVerifier) (*VerifiedRound, error) {
	if err := request.Validate(); err != nil {
		return nil, err
	}
	if len(ch) != len(request.CH) {
		return nil, fmt.Errorf("CH key count differs")
	}
	for i, cfg := range request.CH {
		shape, _ := NewCH(cfg)
		if err := expectedVerifier(ch[i], shape); err != nil {
			return nil, err
		}
		if ch[i].suite.Backend != roBackend(ro) {
			return nil, fmt.Errorf("mixed round backends")
		}
	}
	roShape, _ := NewRO(request.RO)
	if err := expectedVerifier(ro, roShape); err != nil {
		return nil, err
	}
	var pcShape frontend.Circuit = &pay.Circuit{Algorithm: request.PaymentAlgorithm}
	if err := expectedVerifier(pc, pcShape); err != nil {
		return nil, err
	}
	if pc.suite.Backend != ro.suite.Backend {
		return nil, fmt.Errorf("mixed round backends")
	}
	var p RoundProposal
	if err := ReadRoundJSON(filepath.Join(directory, "proposal.json"), &p); err != nil {
		return nil, err
	}
	if err := checkRoundContext(p.Version, p.SID, p.Tau, p.Round, request); err != nil {
		return nil, err
	}
	if _, err := canonicalVariable(p.DataHash); err != nil {
		return nil, err
	}
	if len(p.Records) != request.Records {
		return nil, fmt.Errorf("proof record count differs")
	}
	expectedNames := map[string]bool{"proposal.json": true, "pc": true}
	for row := 0; row < request.Records; row++ {
		expectedNames[fmt.Sprintf("ro-%06d", row)] = true
		for slot := range request.CH {
			expectedNames[fmt.Sprintf("ch-%06d", row*len(request.CH)+slot)] = true
		}
	}
	entries, err := os.ReadDir(directory)
	if err != nil {
		return nil, err
	}
	if len(entries) != len(expectedNames) {
		return nil, fmt.Errorf("round directory coverage differs")
	}
	for _, entry := range entries {
		if !expectedNames[entry.Name()] {
			return nil, fmt.Errorf("unexpected round file")
		}
	}
	payment, err := pc.LoadProof(filepath.Join(directory, "pc"), p.PC)
	if err != nil {
		return nil, fmt.Errorf("PC: %w", err)
	}
	anchor, conversionErr := paymentToken(request.PaymentAnchor)
	if conversionErr != nil {
		return nil, conversionErr
	}
	if err = pay.CheckPublicInputs(payment.Inputs(), anchor); err != nil {
		return nil, fmt.Errorf("payment anchor differs: %w", err)
	}
	verified := &VerifiedRound{dataHash: new(big.Int).Set(p.DataHash)}
	// Deep-copy caller-owned slices, values and big integers.
	raw, err := json.Marshal(request)
	if err != nil {
		return nil, err
	}
	if err = json.Unmarshal(raw, &verified.request); err != nil {
		return nil, err
	}
	for row, rec := range p.Records {
		if rec.Index != uint64(row) || len(rec.CH) != len(request.CH) {
			return nil, fmt.Errorf("proof record order/object coverage differs")
		}
		rp, err := ro.LoadProof(filepath.Join(directory, fmt.Sprintf("ro-%06d", row)), rec.RO)
		if err != nil {
			return nil, fmt.Errorf("RO record %d: %w", row, err)
		}
		rc, _ := NewRO(request.RO)
		inputs := rp.Inputs()
		if slot := recordSlot(request.RO.Objects); slot >= 0 {
			n, err := canonicalVariable(inputs[1+slot])
			if err != nil {
				return nil, err
			}
			verified.records = append(verified.records, fmt.Sprintf("%064x", n))
		}
		rc.Tau = inputs[0]
		for j := range rc.Digests {
			rc.Digests[j] = inputs[1+j]
		}
		for j := range rc.Roots {
			rc.Roots[j] = inputs[1+len(rc.Digests)+j]
		}
		for slot, cfg := range request.CH {
			index := uint64(row*len(request.CH) + slot)
			entry := rec.CH[slot]
			if entry.Index != index {
				return nil, fmt.Errorf("CH order/index differs")
			}
			cp, err := ch[slot].LoadProof(filepath.Join(directory, fmt.Sprintf("ch-%06d", index)), entry.Files)
			if err != nil {
				return nil, fmt.Errorf("CH object %d: %w", index, err)
			}
			cc, err := cp.CHPublic(cfg)
			if err != nil {
				return nil, err
			}
			if err = CheckRequest(cc, rc, slot, cfg, request.Parameters[slot], request.RO, request.Roots, request.SID, request.Tau, request.Round, index); err != nil {
				return nil, fmt.Errorf("CH object %d request/link: %w", index, err)
			}
			commitment, err := canonicalVariable(cc.Commitment)
			if err != nil {
				return nil, err
			}
			verified.commitments = append(verified.commitments, commitment)
		}
	}
	if err := uniqueRecords(verified.records); err != nil {
		return nil, err
	}
	return verified, nil
}

func roBackend(v *PublicVerifier) string {
	if v == nil || v.suite == nil {
		return ""
	}
	return v.suite.Backend
}

func (v *VerifiedRound) CheckDelivery(d RoundDelivery) error {
	if v == nil {
		return fmt.Errorf("round proofs have not been verified")
	}
	h, err := DeliveryDataHash(v.request, d)
	if err != nil {
		return err
	}
	if h.Cmp(v.dataHash) != 0 {
		return fmt.Errorf("delivered data hash differs")
	}
	for row, rec := range d.Records {
		for slot, obj := range rec.Objects {
			index := row*len(v.request.CH) + slot
			input := CHInput{SID: v.request.SID, Round: v.request.Round, ObjectIndex: uint64(index), Opening: obj.Opening}
			commitment, err := OutputCommitment(v.request.CH[slot], input, obj.Output)
			if err != nil {
				return fmt.Errorf("output %d opening: %w", index, err)
			}
			if commitment.Cmp(v.commitments[index]) != 0 {
				return fmt.Errorf("output %d commitment differs", index)
			}
		}
	}
	return nil
}

// ReadRoundJSON bounds file size and rejects unknown fields, duplicate keys,
// trailing JSON and malformed values. No paths from this JSON are followed.
func ReadRoundJSON(path string, target any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, (16<<20)+1))
	if err != nil {
		return err
	}
	if len(b) > 16<<20 {
		return fmt.Errorf("round JSON too large")
	}
	if err = uniqueJSONKeys(json.NewDecoder(bytes.NewReader(b))); err != nil {
		return err
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err = d.Decode(target); err != nil {
		return err
	}
	var extra any
	if err = d.Decode(&extra); err != io.EOF {
		return fmt.Errorf("trailing JSON")
	}
	return nil
}

func uniqueJSONKeys(d *json.Decoder) error {
	t, err := d.Token()
	if err != nil {
		return err
	}
	if delim, ok := t.(json.Delim); ok {
		switch delim {
		case '{':
			seen := map[string]bool{}
			for d.More() {
				k, e := d.Token()
				if e != nil {
					return e
				}
				key, ok := k.(string)
				if !ok || seen[key] {
					return fmt.Errorf("duplicate/invalid JSON key")
				}
				seen[key] = true
				if e = uniqueJSONKeys(d); e != nil {
					return e
				}
			}
		case '[':
			for d.More() {
				if e := uniqueJSONKeys(d); e != nil {
					return e
				}
			}
		default:
			return fmt.Errorf("invalid JSON delimiter")
		}
		_, err = d.Token()
	}
	return err
}

// RoundReceiverConfig is supplied by the buyer. The seller proposal has no VKs.
type RoundReceiverConfig struct {
	Request RoundRequest        `json:"request"`
	CH      []VerifierReference `json:"ch_keys"`
	RO      VerifierReference   `json:"ro_key"`
	PC      VerifierReference   `json:"pc_key"`
}

func (c RoundReceiverConfig) LoadVerifiers(directory string) ([]*PublicVerifier, *PublicVerifier, *PublicVerifier, error) {
	if err := c.Request.Validate(); err != nil {
		return nil, nil, nil, err
	}
	if len(c.CH) != len(c.Request.CH) {
		return nil, nil, nil, fmt.Errorf("trusted CH key count differs")
	}
	ch := make([]*PublicVerifier, len(c.CH))
	for i, ref := range c.CH {
		shape, _ := NewCH(c.Request.CH[i])
		v, err := LoadPublicVerifier(filepath.Join(directory, fmt.Sprintf("ch%d", i)), shape, ref)
		if err != nil {
			return nil, nil, nil, err
		}
		ch[i] = v
	}
	shape, _ := NewRO(c.Request.RO)
	ro, err := LoadPublicVerifier(filepath.Join(directory, "ro"), shape, c.RO)
	if err != nil {
		return nil, nil, nil, err
	}
	var pcShape frontend.Circuit = &pay.Circuit{Algorithm: c.Request.PaymentAlgorithm}
	pc, err := LoadPublicVerifier(filepath.Join(directory, "pc"), pcShape, c.PC)
	return ch, ro, pc, err
}
