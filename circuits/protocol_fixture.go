package verimask

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	secp "github.com/consensys/gnark-crypto/ecc/secp256k1/ecdsa"
	"github.com/consensys/gnark/frontend"
	pay "github.com/ustcoliver/verimask/payment"
	"math/big"
	"os"
	"path/filepath"
	"sort"
	"time"
)

type ContractProof struct {
	ID       []byte
	Key      []*big.Int
	Path     [][]byte
	Position uint64
	Proof    []byte
	Inputs   []*big.Int
}

func (p ContractProof) ABI() ABIValue {
	path := make([]ABIValue, len(p.Path))
	for i, h := range p.Path {
		path[i] = B32(h)
	}
	return ABITuple(B32(p.ID), ABIUintArray(p.Key), ABIArray(path...), U(p.Position), ABIBytes(p.Proof), ABIUintArray(p.Inputs))
}

type ContractEvidence struct {
	CH, RO []ContractProof
	PC     ContractProof
}

func (e ContractEvidence) ABI() ABIValue {
	ch := make([]ABIValue, len(e.CH))
	for i, p := range e.CH {
		ch[i] = p.ABI()
	}
	ro := make([]ABIValue, len(e.RO))
	for i, p := range e.RO {
		ro[i] = p.ABI()
	}
	return ABITuple(ABIArray(ch...), ABIArray(ro...), e.PC.ABI())
}
func (e ContractEvidence) CommitmentsHash() []byte {
	v := make([]*big.Int, len(e.CH))
	for i, p := range e.CH {
		v[i] = p.Inputs[3]
	}
	return ABIHash(ABIUintArray(v))
}

type ContractMessage struct {
	SID                           *big.Int
	Round                         uint64
	DataHash                      *big.Int
	EvidenceHash, CommitmentsHash []byte
	Due                           uint64
	Previous                      *big.Int
}

func (m ContractMessage) ABI() ABIValue {
	return ABITuple(N(m.SID), U(m.Round), N(m.DataHash), B32(m.EvidenceHash), B32(m.CommitmentsHash), U(m.Due), N(m.Previous))
}

type ContractDelivery struct {
	Values   [][]*big.Int
	Openings []*big.Int
}

func (d ContractDelivery) ABI() ABIValue {
	v := make([]ABIValue, len(d.Values))
	for i, a := range d.Values {
		v[i] = ABIUintArray(a)
	}
	return ABITuple(ABIArray(v...), ABIUintArray(d.Openings))
}
func matrix(v [][]*big.Int) ABIValue {
	out := make([]ABIValue, len(v))
	for i, a := range v {
		out[i] = ABIUintArray(a)
	}
	return ABIArray(out...)
}
func bytes32Array(v [][]byte) ABIValue {
	out := make([]ABIValue, len(v))
	for i, a := range v {
		out[i] = B32(a)
	}
	return ABIArray(out...)
}

type ContractRequest struct {
	Roots                   []*big.Int
	IDs                     [][]byte
	Rules, Segments, Shifts [][]*big.Int
	Metas                   []*big.Int
	Widths                  [][]*big.Int
	Arities                 []*big.Int
	ROID, PCID              []byte
	Counts                  []*big.Int
}

func (r ContractRequest) ABI() ABIValue {
	return ABITuple(ABIUintArray(r.Roots), bytes32Array(r.IDs), matrix(r.Rules), matrix(r.Segments), matrix(r.Shifts), ABIUintArray(r.Metas), matrix(r.Widths), ABIUintArray(r.Arities), B32(r.ROID), B32(r.PCID), ABIUintArray(r.Counts))
}
func RuleLayout(c CHConfig, p CHParameters) (rules, segments, shifts []*big.Int, err error) {
	x, err := NewCH(c)
	if err != nil {
		return
	}
	if err = assignParameters(x, p); err != nil {
		return
	}
	parts := append([]*CHCircuit{x}, x.Extra...)
	for _, part := range parts {
		part.SID, part.Tau, part.Digest, part.Commitment, part.Round, part.ObjectIndex = Int(0), Int(0), Int(0), Int(0), Int(0), Int(0)
		var v []frontend.Variable
		v, err = EncodeCHPublic(part)
		if err != nil {
			return
		}
		segments = append(segments, Int(uint64(len(v))))
		_, _, widths := publicParts(part)
		bits := 0
		for _, w := range widths {
			if bits+w > 248 {
				break
			}
			bits += w
		}
		shifts = append(shifts, Int(uint64(bits-128)))
		for _, word := range v {
			var n *big.Int
			n, err = canonicalVariable(word)
			if err != nil {
				return
			}
			rules = append(rules, n)
		}
	}
	return
}

type KeyEntry struct {
	ID         []byte
	Key        []*big.Int
	Descriptor string
	Source     string
	SHA        Artifact
	Path       [][]byte
	Index      uint64
}

func KeyManifest(entries []*KeyEntry) ([]byte, error) {
	sort.Slice(entries, func(i, j int) bool { return bytes.Compare(entries[i].ID, entries[j].ID) < 0 })
	n := 1
	for n < len(entries) {
		n *= 2
	}
	leaves := make([][]byte, n)
	for i := range leaves {
		leaves[i] = make([]byte, 32)
	}
	for i, e := range entries {
		if i > 0 && bytes.Equal(entries[i-1].ID, e.ID) {
			return nil, fmt.Errorf("duplicate circuit ID")
		}
		leaves[i] = ABIHash(B32(e.ID), B32(ABIHash(ABIUintArray(e.Key))))
		e.Index = uint64(i)
	}
	layers := [][][]byte{leaves}
	for len(leaves) > 1 {
		next := make([][]byte, len(leaves)/2)
		for i := range next {
			next[i] = Keccak(leaves[2*i], leaves[2*i+1])
		}
		layers = append(layers, next)
		leaves = next
	}
	for i, e := range entries {
		index := i
		for _, layer := range layers[:len(layers)-1] {
			e.Path = append(e.Path, layer[index^1])
			index /= 2
		}
	}
	return leaves[0], nil
}

// PrepareProtocol uses synthetic local test keys and file exchange only. The
// complete shared Groth16 protocol is exercised by the accompanying EVM tests.
type ProtocolOptions struct {
	VC, DC                       []byte
	PaymentAlgorithm             pay.Algorithm
	PaymentSuite                 string
	PaymentKey                   []*big.Int
	KeysFrom                     string
	BaseTime, Cutoff, StartNonce uint64
	ChainID, ConfirmWindow       uint64
	BatchSeed                    []byte // optional artificial-fixture seed, never production salts
	Rounds, Sessions             int    // zero retains the original three-round, two-session fixture
	ActivationFile               string // optional controller handshake after create/confirm
	LastFault                    string // withhold final payment for an authenticated dispute branch
	DeliveryRounds               int    // zero delivers all rounds; otherwise stop after this many
	SessionCases                 []string
}

func (options ProtocolOptions) dimensions() (rounds, sessions int, err error) {
	rounds, sessions = options.Rounds, options.Sessions
	if rounds == 0 {
		rounds = 3
	}
	if sessions == 0 {
		sessions = 2
	}
	if rounds < 1 || rounds > MaxPaymentRounds || sessions < 1 || sessions > 8 {
		return 0, 0, fmt.Errorf("fixture rounds 1..%d, sessions 1..8", MaxPaymentRounds)
	}
	if options.ActivationFile != "" && sessions != 1 {
		return 0, 0, fmt.Errorf("activation handshake requires one session")
	}
	if options.DeliveryRounds < 0 || options.DeliveryRounds > rounds {
		return 0, 0, fmt.Errorf("delivery round limit")
	}
	if len(options.SessionCases) > 0 && len(options.SessionCases) != sessions {
		return 0, 0, fmt.Errorf("session case count")
	}
	switch options.LastFault {
	case "", "wrongOpening", "invalidCH", "invalidRO", "refusedLast":
	default:
		return 0, 0, fmt.Errorf("unknown final fault")
	}
	return
}

func (options ProtocolOptions) confirmationWindow() (uint64, error) {
	window := options.ConfirmWindow
	if window == 0 {
		window = 10
	}
	// This artificial fixture delivers its first round at base-time + 100.
	if window > 100 {
		return 0, fmt.Errorf("confirmation window must not exceed first delivery deadline (100 seconds)")
	}
	return window, nil
}


func PrepareProtocol(cache, root, poseidonPath string) error {
	return PrepareProtocolWithOptions(cache, root, poseidonPath, ProtocolOptions{})
}
func PrepareProtocolWithOptions(cache, root, poseidonPath string, options ProtocolOptions) error {
	if options.PaymentAlgorithm == "" {
		options.PaymentAlgorithm = pay.DefaultAlgorithm
	}
	if err := options.PaymentAlgorithm.Validate(); err != nil {
		return err
	}
	roundCount, sessionCount, err := options.dimensions()
	if err != nil {
		return err
	}
	confirmWindow, err := options.confirmationWindow()
	if err != nil {
		return err
	}
	closeWindow := uint64(50)
	if err := os.Mkdir(root, 0700); err != nil {
		return err
	}
	if err := ExportPoseidonSolidity(poseidonPath); err != nil {
		return err
	}
	for _, n := range []string{"seller", "buyer", "keys"} {
		if e := os.Mkdir(filepath.Join(root, n), 0700); e != nil {
			return e
		}
	}
	schema, data, cfgs, ps, roCfg := SmokeFixture()
	// Each paid round uses a different endorsed record. Keep the original small
	// circuit shape when possible; larger synthetic sessions need deeper trees.
	perDataset := (roundCount + 1) / 2
	for (1 << schema.Config.RecordDepth) < perDataset {
		schema.Config.RecordDepth++
	}
	minimum := schema.Config.FieldDepth + schema.Config.RecordDepth + 1 + schema.Config.AggregateDepth
	if schema.Config.DMax < minimum {
		schema.Config.DMax = minimum
	}
	roCfg.IMT = schema.Config
	for dataset := range data {
		template := data[dataset].Records[0]
		data[dataset].Records = nil
		for record := 0; record < perDataset; record++ {
			data[dataset].Records = append(data[dataset].Records, Record{ID: uint64(100 + 2*record + dataset), Values: append([]Value(nil), template.Values...)})
		}
	}
	cfgs[0].Additional = []ConditionConfig{{Constraint: Subset, Candidates: 2}}
	ps[0].Additional = []CHParameters{{Candidates: []Value{Numeric(-18), Numeric(13)}}}
	batches := make([]*Batch, 3)
	var roots []*big.Int
	if len(options.BatchSeed) != 0 && len(options.BatchSeed) != 32 {
		return fmt.Errorf("artificial batch seed must contain 32 bytes")
	}
	for i := range batches {
		blind := RandomBlind
		if len(options.BatchSeed) != 0 {
			blind = fixtureBlind(options.BatchSeed, uint64(i))
		}
		b, e := buildBatchWithBlind(schema, data, blind)
		if e != nil {
			return e
		}
		batches[i] = b
		roots = append(roots, b.Root)
	}
	owner, e := NewSigningKey()
	if e != nil {
		return e
	}
	buyer, e := NewSigningKey()
	if e != nil {
		return e
	}
	ownerAddr, buyerAddr := SignerAddress(owner), SignerAddress(buyer)
	if options.KeysFrom != "" {
		var old struct {
			OwnerKey *big.Int `json:"ownerKey"`
			BuyerKey *big.Int `json:"buyerKey"`
		}
		raw, err := os.ReadFile(options.KeysFrom)
		if err != nil {
			return err
		}
		if err = json.Unmarshal(raw, &old); err != nil {
			return err
		}
		owner, err = SigningKeyFromScalar(old.OwnerKey)
		if err != nil {
			return err
		}
		buyer, err = SigningKeyFromScalar(old.BuyerKey)
		if err != nil {
			return err
		}
		ownerAddr, buyerAddr = SignerAddress(owner), SignerAddress(buyer)
	}
	addr := func(n uint64) []byte { return Word(Int(n))[12:] }
	vcAddr, dcAddr := addr(0x1000), addr(0x2000)
	if len(options.VC) > 0 {
		if len(options.VC) != 20 {
			return fmt.Errorf("VC address")
		}
		vcAddr = options.VC
	}
	if len(options.DC) > 0 {
		if len(options.DC) != 20 {
			return fmt.Errorf("DC address")
		}
		dcAddr = options.DC
	}
	baseTime := options.BaseTime
	if baseTime == 0 {
		baseTime = 100
	}
	cutoff := options.Cutoff
	if cutoff == 0 {
		cutoff = 10
	}
	chainID := options.ChainID
	if chainID == 0 {
		chainID = 31337
	}
	domain := MessageDomain{ChainID: Int(chainID), Contract: vcAddr}
	suites := map[string]*Suite{}
	entries := map[string]*KeyEntry{}
	var keys []*KeyEntry
	newSetups := 0
	shapes := map[string]frontend.Circuit{"pc": &pay.Circuit{Algorithm: options.PaymentAlgorithm}}
	roShape, _ := NewRO(roCfg)
	shapes["ro"] = roShape
	for i, cfg := range cfgs {
		shape, err := NewCH(cfg)
		if err != nil {
			return err
		}
		shapes[fmt.Sprintf("ch%d", i)] = shape
	}
	for _, name := range []string{"ch0", "ch1", "ch2", "ch3", "ro", "pc"} {

		dir := filepath.Join(cache, "groth16_"+name)
		var s *Suite
		if name == "pc" {
			dir = options.PaymentSuite
			if dir == "" || len(options.PaymentKey) != 3 {
				return fmt.Errorf("payment suite and bound verifier key required")
			}
			s, e = LoadSuite(dir, shapes[name])
		} else if cache != "" {
			dir = filepath.Join(cache, name)
			s, e = LoadSuite(dir, shapes[name])
		} else {
			newSetups++
			s, e = TestSetup("groth16", shapes[name])
			if e != nil {
				return e
			}
			dir = filepath.Join(root, "keys", name)
			_, e = s.Save(dir)
		}
		if e != nil {
			return e
		}

		exportSolidity := s.ExportSolidity
		if name == "pc" {
			exportSolidity = s.ExportPaymentVerifier
		}
		if e = exportSolidity(filepath.Join(root, "keys", name+".sol")); e != nil {
			return e
		}
		var key []*big.Int
		var err error
		if name == "pc" {
			key = options.PaymentKey
		} else {
			key, err = EthereumKey(s)
		}
		if err != nil {
			return err
		}
		ccs, err := fileArtifact(filepath.Join(dir, "ccs.bin"))
		if err != nil {
			return err
		}
		ccsHash, err := hex.DecodeString(ccs.SHA256)
		if err != nil {
			return err
		}
		id := ABIHash(B32(Keccak([]byte(s.Descriptor))), B32(ccsHash))
		vkA, err := fileArtifact(filepath.Join(dir, "vk.bin"))
		if err != nil {
			return err
		}
		entry := &KeyEntry{ID: id, Key: key, Descriptor: s.Descriptor, Source: dir, SHA: vkA}
		entries[name] = entry
		keys = append(keys, entry)
		suites[name] = s
	}
	vkRoot, e := KeyManifest(keys)
	if e != nil {
		return e
	}
	if e = writeJSON(filepath.Join(root, "key-manifest.json"), keys); e != nil {
		return e
	}
	cr := ContractRequest{Roots: roots, ROID: entries["ro"].ID, PCID: entries["pc"].ID}
	for i := 0; i < roundCount; i++ {
		cr.Counts = append(cr.Counts, Int(1))
	}
	for i, cfg := range cfgs {
		rules, segments, shifts, err := RuleLayout(cfg, ps[i])
		if err != nil {
			return err
		}
		cr.IDs = append(cr.IDs, entries[fmt.Sprintf("ch%d", i)].ID)
		cr.Rules = append(cr.Rules, rules)
		cr.Segments = append(cr.Segments, segments)
		cr.Shifts = append(cr.Shifts, shifts)
		cr.Metas = append(cr.Metas, compactMeta(cfg.Schema, cfg.Object, uint64(cfg.Mask)))
		var widths []*big.Int
		for _, w := range valueWidths(cfg.Object) {
			widths = append(widths, Int(uint64(w)))
		}
		cr.Widths = append(cr.Widths, widths)
		n := 1
		if cfg.Mask == ConditionOnly {
			n = 0
		}
		if cfg.Mask == Interval {
			n = 2
		}
		cr.Arities = append(cr.Arities, Int(uint64(n)))
	}
	creationRequest := cr
	creationRequest.Counts = nil
	headerHash := ABIHash(creationRequest.ABI())
	rootHash := ABIHash(Address(dcAddr), U(cutoff), ABIUintArray(roots))
	partitionHash := ABIHash(ABIUintArray(cr.Counts))
	fixtures := map[string]any{"request": Hex(ABITuple(cr.ABI()).Data), "creation_request": Hex(ABITuple(creationRequest.ABI()).Data), "request_commitment_version": 2, "roots": roots, "owner": Hex(ownerAddr), "buyer": Hex(buyerAddr), "ownerKey": new(big.Int).SetBytes(owner.Bytes()[64:96]), "buyerKey": new(big.Int).SetBytes(buyer.Bytes()[64:96]), "vc": Hex(vcAddr), "dc": Hex(dcAddr), "vkRoot": Hex(vkRoot), "setup_count_for_request": 6, "new_setup_calls": newSetups, "reused_suites": 6 - newSetups, "payment_algorithm": options.PaymentAlgorithm, "setup_scope": "local test Setup; production ceremony not implemented"}
	var allSessions []any
	buildCall := func(name string, proof *Proof) (ContractProof, error) {
		bytes, err := proof.SolidityProof()
		entry := entries[name]
		return ContractProof{ID: entry.ID, Key: entry.Key, Path: entry.Path, Position: entry.Index, Proof: bytes, Inputs: proof.Inputs()}, err
	}
	sign := func(k *secp.PrivateKey, sid *big.Int, round, kind uint64, payload []byte) (string, error) {
		sig, err := SignMessage(k, domain, sid, round, kind, payload)
		if err != nil {
			return "", err
		}
		if err = VerifyMessage(SignerAddress(k), domain, sid, round, kind, payload, sig); err != nil {
			return "", err
		}
		return Hex(sig), nil
	}
	for session := 0; session < sessionCount; session++ {
		chain, err := NewPaymentChain(roundCount, options.PaymentAlgorithm)
		if err != nil {
			return err
		}
		rndDO, err := RandomBlind()
		if err != nil {
			return err
		}
		rndDR, err := RandomBlind()
		if err != nil {
			return err
		}
		expiry := baseTime + 900
		if lastDue := baseTime + uint64(50+roundCount*50); lastDue > expiry {
			expiry = lastDue + 100
		}
		params := ABITuple(Address(ownerAddr), Address(buyerAddr), Address(dcAddr), B32(headerHash), B32(rootHash), B32(vkRoot), B32(partitionHash), U(cutoff), U(options.StartNonce+uint64(session)), U(uint64(roundCount)), U(100), U(200), U(100), N(chain.Anchor()), N(rndDO), N(rndDR), U(baseTime+confirmWindow), U(expiry), U(40), U(closeWindow))
		sid := new(big.Int).Mod(new(big.Int).SetBytes(ABIHash(U(chainID), Address(vcAddr), params)), new(big.Int).Set(eccScalar()))
		tau, err := Hash(0x564d0101, sid, rndDO, rndDR)
		if err != nil {
			return err
		}
		theta := ABIHash(params, N(tau))
		if options.ActivationFile != "" {
			fixtures["sessions"] = []any{map[string]any{"params": Hex(params.Data), "sid": sid, "tau": tau, "theta": Hex(theta), "anchor": chain.Anchor()}}
			if err = writeJSON(filepath.Join(root, "session-ready.json"), fixtures); err != nil {
				return err
			}
			deadline := time.Now().Add(5 * time.Minute)
			for {
				if _, err = os.Stat(options.ActivationFile); err == nil {
					break
				}
				if !os.IsNotExist(err) || time.Now().After(deadline) {
					return fmt.Errorf("activation handshake: %w", err)
				}
				time.Sleep(100 * time.Millisecond)
			}
		}
		sd := filepath.Join(root, "seller", fmt.Sprintf("session%d", session))
		bd := filepath.Join(root, "buyer", fmt.Sprintf("session%d", session))
		if err = os.Mkdir(sd, 0700); err != nil {
			return err
		}
		if err = os.Mkdir(bd, 0700); err != nil {
			return err
		}
		trusted := RoundReceiverConfig{}
		trustedDir := filepath.Join(bd, "trusted")
		if err = os.Mkdir(trustedDir, 0700); err != nil {
			return err
		}
		for i, c := range cfgs {
			shape, _ := NewCH(c)
			ref, err := suites[fmt.Sprintf("ch%d", i)].SaveVerifier(filepath.Join(trustedDir, fmt.Sprintf("ch%d", i)), shape)
			if err != nil {
				return err
			}
			trusted.CH = append(trusted.CH, ref)
		}
		trusted.RO, err = suites["ro"].SaveVerifier(filepath.Join(trustedDir, "ro"), roShape)
		if err != nil {
			return err
		}
		trusted.PC, err = suites["pc"].SaveVerifier(filepath.Join(trustedDir, "pc"), shapes["pc"])
		if err != nil {
			return err
		}
		sender := NewPaymentSender(chain, sid, domain, buyer)
		receiver := NewPaymentReceiver(sid, chain.Anchor(), domain, buyerAddr, roundCount, options.PaymentAlgorithm)
		var rounds []any
		lastRound := roundCount
		if options.DeliveryRounds > 0 {
			lastRound = options.DeliveryRounds
		}
		for round := 1; round <= lastRound; round++ {
			prev, _ := chain.Token(round - 1)
			token, _ := chain.Token(round)
			request := RoundRequest{SID: sid, Tau: tau, Round: uint64(round), Records: 1, CH: cfgs, Parameters: ps, RO: roCfg, Roots: roots, PaymentAnchor: prev, PaymentAlgorithm: options.PaymentAlgorithm}
			trusted.Request = request
			ownerRound := filepath.Join(sd, fmt.Sprintf("round%d", round))
			if err = os.Mkdir(ownerRound, 0700); err != nil {
				return err
			}
			proposalDir := filepath.Join(bd, fmt.Sprintf("round%d", round))
			delivery := RoundDelivery{Version: 1, SID: sid, Tau: tau, Round: uint64(round)}
			dataset := (round - 1) % 2
			record := (round - 1) / 2
			ro, err := AssignRO(roCfg, batches[0], dataset, record, tau, roots, 0)
			if err != nil {
				return err
			}
			rp, err := suites["ro"].Prove(ro)
			if err != nil {
				return err
			}
			if _, err = rp.Save(filepath.Join(ownerRound, "ro")); err != nil {
				return err
			}
			rc, err := buildCall("ro", rp)
			if err != nil {
				return err
			}
			evidence := ContractEvidence{RO: []ContractProof{rc}}
			rec := DeliveredRecord{Index: 0}
			cd := ContractDelivery{}
			var chProofs []*Proof
			for i, cfg := range cfgs {
				leaf, err := batches[0].Leaf(dataset, record, cfg.Object)
				if err != nil {
					return err
				}
				in, err := BatchCHInput(leaf, sid, tau, uint64(round), uint64(i))
				if err != nil {
					return err
				}
				a, out, err := AssignCH(cfg, ps[i], in)
				if err != nil {
					return err
				}
				name := fmt.Sprintf("ch%d", i)
				proof, err := suites[name].Prove(a)
				if err != nil {
					return err
				}
				chProofs = append(chProofs, proof)
				if _, err = proof.Save(filepath.Join(ownerRound, name)); err != nil {
					return err
				}
				call, err := buildCall(name, proof)
				if err != nil {
					return err
				}
				evidence.CH = append(evidence.CH, call)
				rec.Objects = append(rec.Objects, DeliveredObject{Index: uint64(i), Output: out, Opening: in.Opening})
				var values []*big.Int
				for _, v := range out {
					vars, err := cfg.Object.Assignment(v)
					if err != nil {
						return err
					}
					for _, v := range vars {
						n, err := canonicalVariable(v)
						if err != nil {
							return err
						}
						values = append(values, n)
					}
				}
				cd.Values = append(cd.Values, values)
				cd.Openings = append(cd.Openings, in.Opening)
			}
			delivery.Records = []DeliveredRecord{rec}
			pcAssignment, err := PaymentAssignment(options.PaymentAlgorithm, prev, token)
			if err != nil {
				return err
			}
			pc, err := suites["pc"].Prove(pcAssignment)
			if err != nil {
				return err
			}
			if _, err = pc.Save(filepath.Join(ownerRound, "pc")); err != nil {
				return err
			}
			evidence.PC, err = buildCall("pc", pc)
			if err != nil {
				return err
			}
			if err = SaveRoundProposal(proposalDir, request, delivery, [][]*Proof{chProofs}, []*Proof{rp}, pc); err != nil {
				return err
			}
			if err = writeJSON(filepath.Join(ownerRound, "delivery.json"), delivery); err != nil {
				return err
			}
			if err = writeJSON(filepath.Join(ownerRound, "buyer-request.json"), trusted); err != nil {
				return err
			}
			cv, rv, pv, err := trusted.LoadVerifiers(trustedDir)
			if err != nil {
				return err
			}
			verified, err := VerifyRound(proposalDir, request, cv, rv, pv)
			if err != nil {
				return err
			}
			if err = sender.CheckRound(verified); err != nil {
				return err
			}
			h, err := DeliveryDataHash(request, delivery)
			if err != nil {
				return err
			}
			m := ContractMessage{SID: sid, Round: uint64(round), DataHash: h, EvidenceHash: ABIHash(evidence.ABI()), CommitmentsHash: evidence.CommitmentsHash(), Due: baseTime + uint64(50+round*50), Previous: prev}
			pcSig, err := sign(buyer, sid, uint64(round), 3, ABIHash(evidence.PC.ABI()))
			if err != nil {
				return err
			}
			proposalSig, err := sign(owner, sid, uint64(round), 0, ABIHash(m.ABI()))
			if err != nil {
				return err
			}
			confirmSig, err := sign(buyer, sid, uint64(round), 1, ABIHash(m.ABI()))
			if err != nil {
				return err
			}
			deliverySig, err := sign(owner, sid, uint64(round), 2, ABIHash(B32(ABIHash(m.ABI())), B32(ABIHash(cd.ABI()))))
			if err != nil {
				return err
			}
			if err = verified.CheckDelivery(delivery); err != nil {
				return err
			}
			fault := ""
			if round == lastRound {
				fault = options.LastFault
				if len(options.SessionCases) > 0 {
					fault = options.SessionCases[session]
					if fault == "normal" {
						fault = ""
					}
				}
			}
			paymentSig := "0x"
			if fault == "" || fault == "refusedLast" {
				if err = writeJSON(filepath.Join(bd, fmt.Sprintf("delivered%d.json", round)), delivery); err != nil {
					return err
				}
			}
			if fault == "" {
				released, paymentBytes, err := sender.Release(verified, delivery)
				if err != nil {
					return err
				}
				if released.Cmp(token) != 0 {
					return fmt.Errorf("released token differs")
				}
				if err = receiver.Accept(round, released, paymentBytes); err != nil {
					return err
				}
				paymentSig = Hex(paymentBytes)
			}
			if fault == "wrongOpening" {
				bad := delivery
				bad.Records = append([]DeliveredRecord{}, delivery.Records...)
				bad.Records[0].Objects = append([]DeliveredObject{}, delivery.Records[0].Objects...)
				bad.Records[0].Objects[0].Opening = new(big.Int).Add(delivery.Records[0].Objects[0].Opening, Int(1))
				if verified.CheckDelivery(bad) == nil {
					return fmt.Errorf("wrong opening accepted")
				}
				if err = writeJSON(filepath.Join(bd, "fault-delivery.json"), bad); err != nil {
					return err
				}
			}
			previousSig := "0x"
			if round > 1 {
				previousSig, err = sign(buyer, sid, uint64(round-1), 4, ABIHash(N(prev)))
				if err != nil {
					return err
				}
			}
			if err = VerifyPayment(chain.Anchor(), token, round, options.PaymentAlgorithm); err != nil {
				return err
			}
			row := map[string]any{"message": Hex(ABITuple(m.ABI()).Data), "evidence": Hex(ABITuple(evidence.ABI()).Data), "data": Hex(ABITuple(cd.ABI()).Data), "proposalSig": proposalSig, "confirmSig": confirmSig, "deliverySig": deliverySig, "pcSig": pcSig, "previousSig": previousSig, "paymentSig": paymentSig, "token": token}
			// DO-signed faulty proof and delivery cases; caller corruption without a
			// matching signature must fail authentication instead of penalizing DO.
			variants := map[string]any{}
			for _, name := range []string{"invalidCH", "invalidRO"} {
				bad := evidence
				bad.CH = append([]ContractProof{}, evidence.CH...)
				bad.RO = append([]ContractProof{}, evidence.RO...)
				if name == "invalidCH" {
					bad.CH[0].Proof = append([]byte{}, bad.CH[0].Proof...)
					bad.CH[0].Proof[0] ^= 1
				} else {
					bad.RO[0].Proof = append([]byte{}, bad.RO[0].Proof...)
					bad.RO[0].Proof[0] ^= 1
				}
				bm := m
				bm.EvidenceHash = ABIHash(bad.ABI())
				sig, err := sign(owner, sid, uint64(round), 0, ABIHash(bm.ABI()))
				if err != nil {
					return err
				}
				variants[name] = map[string]any{"message": Hex(ABITuple(bm.ABI()).Data), "evidence": Hex(ABITuple(bad.ABI()).Data), "proposalSig": sig}
			}
			for _, name := range []string{"wrongNumber", "wrongMask", "wrongOpening", "wrongBottom", "wrongOrder"} {
				bad := ContractDelivery{Values: make([][]*big.Int, len(cd.Values)), Openings: make([]*big.Int, len(cd.Openings))}
				for i, v := range cd.Values {
					for _, n := range v {
						bad.Values[i] = append(bad.Values[i], new(big.Int).Set(n))
					}
					bad.Openings[i] = new(big.Int).Set(cd.Openings[i])
				}
				switch name {
				case "wrongNumber":
					bad.Values[2][0].Add(bad.Values[2][0], Int(1))
				case "wrongMask":
					bad.Values[1][5].Add(bad.Values[1][5], Int(1))
				case "wrongOpening":
					bad.Openings[0].Add(bad.Openings[0], Int(1))
				case "wrongBottom":
					bad.Openings[3].Add(bad.Openings[3], Int(1))
				case "wrongOrder":
					bad.Values[0], bad.Values[2] = bad.Values[2], bad.Values[0]
				}
				sig, err := sign(owner, sid, uint64(round), 2, ABIHash(B32(ABIHash(m.ABI())), B32(ABIHash(bad.ABI()))))
				if err != nil {
					return err
				}
				variants[name] = map[string]any{"data": Hex(ABITuple(bad.ABI()).Data), "deliverySig": sig}
			}
			row["variants"] = variants
			rounds = append(rounds, row)
			fmt.Println("Verified protocol", session, "round", round, "6 proofs")
		}
		allSessions = append(allSessions, map[string]any{"params": Hex(params.Data), "sid": sid, "tau": tau, "theta": Hex(theta), "anchor": chain.Anchor(), "rounds": rounds})
	}
	fixtures["sessions"] = allSessions
	fixtures["last_fault"] = options.LastFault
	fixtures["delivery_round_limit"] = options.DeliveryRounds
	fixtures["complete"] = true
	return writeJSON(filepath.Join(root, "fixture.json"), fixtures)
}

func eccScalar() *big.Int {
	r, _ := new(big.Int).SetString("21888242871839275222246405745257275088548364400416034343698204186575808495617", 10)
	return r
}
