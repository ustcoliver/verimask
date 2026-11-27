package verimask

import (
	"encoding/json"
	"github.com/ustcoliver/verimask/payment"
	"math"
	"math/big"
	"os"
	"path/filepath"
	"testing"
)

func copyDelivery(t *testing.T, d RoundDelivery) RoundDelivery {
	t.Helper()
	b, err := json.Marshal(d)
	if err != nil {
		t.Fatal(err)
	}
	var out RoundDelivery
	if err = json.Unmarshal(b, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestRoundDataHashAndCommitmentChecks(t *testing.T) {
	_, _, cfg, params, ro := SmokeFixture()
	r := RoundRequest{PaymentAlgorithm: payment.Keccak256, SID: Int(123), Tau: Int(456), Round: 1, Records: 1, CH: cfg, Parameters: params, RO: ro, Roots: []*big.Int{Int(1), Int(2), Int(3)}, PaymentAnchor: Int(4)}
	d := RoundDelivery{Version: RoundFormatVersion, SID: r.SID, Tau: r.Tau, Round: r.Round, Records: []DeliveredRecord{{Index: 0, Objects: []DeliveredObject{{Index: 0, Output: []Value{Numeric(-20)}, Opening: Int(10)}, {Index: 1, Output: []Value{Text("2024XXXX")}, Opening: Int(11)}, {Index: 2, Output: []Value{Numeric(7)}, Opening: Int(12)}, {Index: 3, Opening: Int(13)}}}}}
	h, err := DeliveryDataHash(r, d)
	if err != nil {
		t.Fatal(err)
	}
	v := &VerifiedRound{request: r, dataHash: h}
	for i, obj := range d.Records[0].Objects {
		c, e := OutputCommitment(cfg[i], CHInput{SID: r.SID, Round: r.Round, ObjectIndex: uint64(i), Opening: obj.Opening}, obj.Output)
		if e != nil {
			t.Fatal(e)
		}
		v.commitments = append(v.commitments, c)
	}
	if err = v.CheckDelivery(d); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"value", "opening", "bottom-opening", "opening-bound", "missing", "extra", "order", "session", "round", "bottom-value", "string-capacity", "wrong-type"} {
		t.Run(name, func(t *testing.T) {
			bad := copyDelivery(t, d)
			switch name {
			case "value":
				bad.Records[0].Objects[0].Output[0] = Numeric(-19)
			case "opening":
				bad.Records[0].Objects[0].Opening = Int(99)
			case "bottom-opening":
				bad.Records[0].Objects[3].Opening = Int(99)
			case "opening-bound":
				bad.Records[0].Objects[0].Opening = new(big.Int).Lsh(Int(1), 128)
			case "missing":
				bad.Records[0].Objects = bad.Records[0].Objects[:3]
			case "extra":
				bad.Records = append(bad.Records, bad.Records[0])
			case "order":
				bad.Records[0].Objects[0], bad.Records[0].Objects[1] = bad.Records[0].Objects[1], bad.Records[0].Objects[0]
			case "session":
				bad.SID = Int(124)
			case "round":
				bad.Round++
			case "bottom-value":
				bad.Records[0].Objects[3].Output = []Value{Text("EV-A")}
			case "string-capacity":
				bad.Records[0].Objects[1].Output = []Value{Text("123456789")}
			case "wrong-type":
				bad.Records[0].Objects[0].Output = []Value{Text("-20")}
			}
			if v.CheckDelivery(bad) == nil {
				t.Fatal("invalid delivery accepted")
			}
		})
	}
	// Opening changes leave H(DS) unchanged but must fail commitment opening.
	bad := copyDelivery(t, d)
	bad.Records[0].Objects[3].Opening = Int(999)
	bh, err := DeliveryDataHash(r, bad)
	if err != nil || bh.Cmp(h) != 0 {
		t.Fatal("data hash unexpectedly includes openings")
	}
	// Changing the advertised hash cannot bypass the proven output commitment.
	bad = copyDelivery(t, d)
	bad.Records[0].Objects[0].Output[0] = Numeric(-19)
	bh, err = DeliveryDataHash(r, bad)
	if err != nil {
		t.Fatal(err)
	}
	original := v.dataHash
	v.dataHash = bh
	if v.CheckDelivery(bad) == nil {
		t.Fatal("hash replacement bypassed commitment")
	}
	v.dataHash = original
}

func TestRoundOutputEncodingBoundaries(t *testing.T) {
	_, _, cfg, params, ro := SmokeFixture()
	r := RoundRequest{PaymentAlgorithm: payment.Keccak256, SID: Int(1), Tau: Int(2), Round: 1, Records: 1, CH: cfg[:1], Parameters: params[:1], RO: ro, Roots: []*big.Int{Int(1), Int(2), Int(3)}, PaymentAnchor: Int(4)}
	r.RO.Objects = r.RO.Objects[:1]
	d := RoundDelivery{Version: RoundFormatVersion, SID: r.SID, Tau: r.Tau, Round: 1, Records: []DeliveredRecord{{Objects: []DeliveredObject{{Opening: Int(1)}}}}}
	for _, n := range []int64{math.MinInt64, -1, 0, 1, math.MaxInt64} {
		d.Records[0].Objects[0].Output = []Value{Numeric(n)}
		if _, err := DeliveryDataHash(r, d); err != nil {
			t.Fatal(err)
		}
	}
	r.CH[0].Mask = Interval
	d.Records[0].Objects[0].Output = []Value{Numeric(-20), Numeric(-15)}
	h, err := DeliveryDataHash(r, d)
	if err != nil {
		t.Fatal(err)
	}
	d.Records[0].Objects[0].Output[0], d.Records[0].Objects[0].Output[1] = d.Records[0].Objects[0].Output[1], d.Records[0].Objects[0].Output[0]
	h2, err := DeliveryDataHash(r, d)
	if err != nil || h.Cmp(h2) == 0 {
		t.Fatal("interval order not bound")
	}
	r.CH[0] = cfg[1]
	r.Parameters[0] = params[1]
	r.RO.Objects[0] = cfg[1].Object
	for _, capacity := range []int{1, 31, 32, 64} {
		r.CH[0].Object.MaxBytes = capacity
		r.CH[0].Constraint = Unconstrained
		r.CH[0].Mask = Identity
		r.Parameters[0] = CHParameters{}
		r.RO.Objects[0] = r.CH[0].Object
		for _, size := range []int{0, capacity} {
			d.Records[0].Objects[0].Output = []Value{{Bytes: make([]byte, size)}}
			if _, err := DeliveryDataHash(r, d); err != nil {
				t.Fatal(err)
			}
		}
		d.Records[0].Objects[0].Output = []Value{{Bytes: make([]byte, capacity+1)}}
		if _, err := DeliveryDataHash(r, d); err == nil {
			t.Fatal("oversize string accepted")
		}
	}
}

func TestRoundJSONRejectsAmbiguity(t *testing.T) {
	for _, s := range []string{`{"version":1,"version":1}`, `{"version":1,"unknown":0}`, `{"version":1} {}`, `{"records":[{"index":0,"index":0}]}`, `{"version":`} {
		path := filepath.Join(t.TempDir(), "bad.json")
		if err := os.WriteFile(path, []byte(s), 0600); err != nil {
			t.Fatal(err)
		}
		var out RoundProposal
		if ReadRoundJSON(path, &out) == nil {
			t.Fatalf("ambiguous JSON accepted: %s", s)
		}
	}
}
