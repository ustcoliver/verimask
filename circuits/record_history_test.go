package verimask

import (
	"encoding/json"
	"fmt"
	"math/big"
	"path/filepath"
	"strings"
	"testing"

	"github.com/consensys/gnark/frontend"
	"github.com/ustcoliver/verimask/payment"
)

func historyRound(round uint64, ids ...int) *VerifiedRound {
	_, _, cfg, params, ro := SmokeFixture()
	v := &VerifiedRound{request: RoundRequest{SID: Int(1), Tau: Int(2), Round: round, Records: len(ids), CH: cfg, Parameters: params, RO: ro, Roots: []*big.Int{Int(1), Int(2), Int(3)}, PaymentAlgorithm: payment.SHA256, PaymentAnchor: Int(4)}}
	for _, id := range ids {
		v.records = append(v.records, fmt.Sprintf("%064x", id))
	}
	return v
}

func TestRoundHistoryAndBounds(t *testing.T) {
	var h RoundHistory
	if h.Check(historyRound(2, 1)) == nil || h.Check(historyRound(1, 1, 1)) == nil {
		t.Fatal("out-of-order or repeated record accepted")
	}
	first := historyRound(1, 1, 2)
	if err := h.Check(first); err != nil {
		t.Fatal(err)
	}
	if h.NextRound != 0 {
		t.Fatal("proposal check mutated history")
	}
	if err := h.Accept(first); err != nil {
		t.Fatal(err)
	}
	if h.Check(historyRound(2, 2, 3)) == nil {
		t.Fatal("cross-round duplicate accepted")
	}
	if h.NextRound != 2 || h.Seen[fmt.Sprintf("%064x", 3)] {
		t.Fatal("rejection mutated history")
	}
	raw, _ := json.Marshal(h)
	var restored RoundHistory
	if err := json.Unmarshal(raw, &restored); err != nil {
		t.Fatal(err)
	}
	next := historyRound(2, 3)
	if err := restored.Check(next); err != nil {
		t.Fatal(err)
	}
	for _, change := range []func(*VerifiedRound){
		func(v *VerifiedRound) { v.request.SID = Int(99) },
		func(v *VerifiedRound) { v.request.Tau = Int(99) },
		func(v *VerifiedRound) { v.request.Roots[0] = Int(99) },
		func(v *VerifiedRound) { v.request.Round = 3 },
		func(v *VerifiedRound) { v.request.Parameters[0].Quantum++ },
	} {
		bad := historyRound(2, 3)
		change(bad)
		if restored.Check(bad) == nil {
			t.Fatal("changed history context accepted")
		}
	}
	for _, round := range []uint64{0, MaxPaymentRounds + 1} {
		if historyRound(round, 1).request.Validate() == nil {
			t.Fatal("invalid round accepted")
		}
	}
	// More than one dataset can contribute to a round; RecordDepth is not a
	// valid global bound for the number of delivered records.
	if err := historyRound(1, 1, 2, 3).request.Validate(); err != nil {
		t.Fatal(err)
	}
}

func TestPaymentSenderAnchorAndHistory(t *testing.T) {
	for _, algorithm := range []payment.Algorithm{payment.SHA256, payment.Keccak256} {
		chain, err := NewPaymentChain(2, algorithm)
		if err != nil {
			t.Fatal(err)
		}
		key, err := NewSigningKey()
		if err != nil {
			t.Fatal(err)
		}
		sender := NewPaymentSender(chain, Int(1), MessageDomain{ChainID: Int(31337), Contract: make([]byte, 20)}, key)
		v := historyRound(1, 1)
		v.request.PaymentAlgorithm = algorithm
		v.request.PaymentAnchor = chain.Anchor()
		if err := sender.CheckRound(v); err != nil {
			t.Fatal(err)
		}
		v.request.PaymentAnchor = new(big.Int).Xor(chain.Anchor(), Int(1))
		if sender.CheckRound(v) == nil {
			t.Fatal("foreign payment anchor accepted")
		}
		if sender.next != 1 || sender.history.NextRound != 0 {
			t.Fatal("rejection advanced payment state")
		}
	}
}

func TestROPositionValidation(t *testing.T) {
	_, _, _, _, cfg := SmokeFixture()
	cfg.Objects[1].Position = cfg.Objects[0].Position
	if cfg.Validate() == nil {
		t.Fatal("same-kind position collision accepted")
	}
	_, _, _, _, valid := SmokeFixture()
	if err := valid.Validate(); err != nil {
		t.Fatal("field and attribute may share a position:", err)
	}
}

func TestRoundRejectsRepeatedSourceProofs(t *testing.T) {
	schema, data, cfgs, params, rc := SmokeFixture()
	// Identical business values in two distinct records remain valid.
	data[0].Records[1].Values = append([]Value(nil), data[0].Records[0].Values...)
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	cfgs, params = cfgs[:1], params[:1]
	rc.Objects, rc.Roots = rc.Objects[:1], 1
	chShape, _ := NewCH(cfgs[0])
	roShape, _ := NewRO(rc)
	pcShape := &payment.Circuit{Algorithm: payment.SHA256}
	var suites []*Suite
	var verifiers []*PublicVerifier
	dir := t.TempDir()
	for i, shape := range []frontend.Circuit{chShape, roShape, pcShape} {
		s, e := TestSetup("groth16", shape)
		if e != nil {
			t.Fatal(e)
		}
		keyDir := filepath.Join(dir, fmt.Sprintf("key-%d", i))
		ref, e := s.SaveVerifier(keyDir, shape)
		if e != nil {
			t.Fatal(e)
		}
		v, e := LoadPublicVerifier(keyDir, shape, ref)
		if e != nil {
			t.Fatal(e)
		}
		suites, verifiers = append(suites, s), append(verifiers, v)
	}
	chain, _ := NewPaymentChain(1, payment.SHA256)
	token, _ := chain.Token(1)
	pa, _ := PaymentAssignment(payment.SHA256, chain.Anchor(), token)
	pc, err := suites[2].Prove(pa)
	if err != nil {
		t.Fatal(err)
	}
	r := RoundRequest{SID: Int(1), Tau: Int(2), Round: 1, Records: 2, CH: cfgs, Parameters: params, RO: rc, Roots: []*big.Int{batch.Root}, PaymentAlgorithm: payment.SHA256, PaymentAnchor: chain.Anchor()}
	for _, duplicate := range []bool{false, true} {
		d := RoundDelivery{Version: 1, SID: r.SID, Tau: r.Tau, Round: 1}
		var ch [][]*Proof
		var ro []*Proof
		for row := 0; row < 2; row++ {
			record := row
			if duplicate {
				record = 0
			}
			leaf, e := batch.Leaf(0, record, cfgs[0].Object)
			if e != nil {
				t.Fatal(e)
			}
			in, e := BatchCHInput(leaf, r.SID, r.Tau, 1, uint64(row))
			if e != nil {
				t.Fatal(e)
			}
			a, out, e := AssignCH(cfgs[0], params[0], in)
			if e != nil {
				t.Fatal(e)
			}
			cp, e := suites[0].Prove(a)
			if e != nil {
				t.Fatal(e)
			}
			ch = append(ch, []*Proof{cp})
			if duplicate && row == 1 {
				ro = append(ro, ro[0]) // Replay the exact same valid RO proof.
			} else {
				ra, e := AssignRO(rc, batch, 0, record, r.Tau, r.Roots, 0)
				if e != nil {
					t.Fatal(e)
				}
				rp, e := suites[1].Prove(ra)
				if e != nil {
					t.Fatal(e)
				}
				ro = append(ro, rp)
			}
			d.Records = append(d.Records, DeliveredRecord{Index: uint64(row), Objects: []DeliveredObject{{Index: uint64(row), Output: out, Opening: in.Opening}}})
		}
		outDir := filepath.Join(dir, fmt.Sprint("round-", duplicate))
		if err := SaveRoundProposal(outDir, r, d, ch, ro, pc); err != nil {
			t.Fatal(err)
		}
		v, err := VerifyRound(outDir, r, verifiers[:1], verifiers[1], verifiers[2])
		if duplicate {
			if err == nil || !strings.Contains(err.Error(), "duplicate source record") {
				t.Fatal("repeated valid source accepted:", err)
			}
		} else if err != nil {
			t.Fatal(err)
		} else if err := v.CheckDelivery(d); err != nil {
			t.Fatal(err)
		}
	}
}
