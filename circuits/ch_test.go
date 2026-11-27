package verimask

import (
	"math"
	"math/big"
	"os"
	"testing"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark/constraint"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/frontend/cs/r1cs"
	"github.com/consensys/gnark/frontend/cs/scs"
)

func solve(t *testing.T, cs constraint.ConstraintSystem, assignment frontend.Circuit, valid bool) {
	t.Helper()
	w, err := frontend.NewWitness(assignment, ecc.BN254.ScalarField())
	if err != nil {
		t.Fatal(err)
	}
	err = cs.IsSolved(w)
	if valid && err != nil {
		t.Fatal(err)
	}
	if !valid && err == nil {
		t.Fatal("invalid witness accepted")
	}
}
func compile(t *testing.T, c frontend.Circuit) constraint.ConstraintSystem {
	t.Helper()
	if os.Getenv("VERIMASK_TEST_BACKEND") == "r1cs" {
		cs, err := frontend.Compile(ecc.BN254.ScalarField(), r1cs.NewBuilder, c)
		if err != nil {
			t.Fatal(err)
		}
		return cs
	}
	cs, err := frontend.Compile(ecc.BN254.ScalarField(), scs.NewBuilder, c)
	if err != nil {
		t.Fatal(err)
	}
	return cs
}
func testInput(v Value) CHInput {
	return CHInput{SID: Int(123), Tau: Int(456), Round: 1, ObjectIndex: 2, DatasetID: 10, RecordID: 20, Value: v, Salt: Int(789), Opening: Int(987)}
}

func TestCHRelations(t *testing.T) {
	number := Object{Kind: Field, ID: 1, Position: 0, Type: Number}
	text := Object{Kind: Field, ID: 2, Position: 1, Type: Bytes, MaxBytes: 8}
	cases := []struct {
		name string
		c    CHConfig
		p    CHParameters
		v    Value
	}{
		{"range_plain", CHConfig{Schema: 1, Object: number, Constraint: Range, Mask: Identity}, CHParameters{Min: Numeric(-30), Max: Numeric(30)}, Numeric(-18)},
		{"range_precision", CHConfig{Schema: 1, Object: number, Constraint: Range, Mask: Precision}, CHParameters{Min: Numeric(-30), Max: Numeric(30), Quantum: 5}, Numeric(-18)},
		{"range_interval", CHConfig{Schema: 1, Object: number, Constraint: Range, Mask: Interval}, CHParameters{Min: Numeric(-30), Max: Numeric(30), Quantum: 5}, Numeric(-18)},
		{"subset", CHConfig{Schema: 1, Object: number, Constraint: Subset, Mask: Identity, Candidates: 3}, CHParameters{Candidates: []Value{Numeric(-18), Numeric(7), Numeric(9)}}, Numeric(7)},
		{"byte_subset", CHConfig{Schema: 1, Object: text, Constraint: Subset, Mask: Identity, Candidates: 2}, CHParameters{Candidates: []Value{Text("EV-A"), Text("EV-B")}}, Text("EV-A")},
		{"prefix_mask", CHConfig{Schema: 1, Object: text, Constraint: Prefix, Mask: PositionMask}, CHParameters{Pattern: Text("2024"), MaskPositions: []bool{false, false, false, false, true, true, true, true}, MaskByte: 'X'}, Text("20241011")},
		{"plain_unconstrained", CHConfig{Schema: 1, Object: text, Constraint: Unconstrained, Mask: Identity}, CHParameters{}, Text("abc")},
		{"condition_only", CHConfig{Schema: 1, Object: Object{Kind: Attribute, ID: 8, Position: 0, Type: Bytes, MaxBytes: 8}, Constraint: Prefix, Mask: ConditionOnly}, CHParameters{Pattern: Text("EV")}, Text("EV-A")},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			circuit, err := NewCH(tc.c)
			if err != nil {
				t.Fatal(err)
			}
			cs := compile(t, circuit)
			fresh := func() *CHCircuit {
				in := testInput(tc.v)
				if tc.c.Object.Kind == Attribute {
					in.RecordID = 0
				}
				a, out, err := AssignCH(tc.c, tc.p, in)
				if err != nil {
					t.Fatal(err)
				}
				opening, err := OutputCommitment(tc.c, in, out)
				if err != nil || opening.Cmp(a.Commitment.(*big.Int)) != 0 {
					t.Fatal("opening mismatch", err)
				}
				return a
			}
			solve(t, cs, fresh(), true)
			mutations := map[string]func(*CHCircuit){
				"sid": func(a *CHCircuit) { a.SID = 124 }, "round": func(a *CHCircuit) { a.Round = 2 }, "object": func(a *CHCircuit) { a.ObjectIndex = 3 }, "session": func(a *CHCircuit) { a.Tau = 457 },
				"dataset": func(a *CHCircuit) { a.DatasetID = 11 }, "leaf_salt": func(a *CHCircuit) { a.Salt = 790 }, "opening": func(a *CHCircuit) { a.Opening = 988 },
				"digest": func(a *CHCircuit) { a.Digest = 1 }, "commitment": func(a *CHCircuit) { a.Commitment = 1 },
			}
			if len(fresh().Output) > 0 {
				mutations["wrong_output"] = func(a *CHCircuit) { a.Output[0] = 0 }
			}
			for name, mutate := range mutations {
				t.Run(name, func(t *testing.T) { a := fresh(); mutate(a); solve(t, cs, a, false) })
			}
		})
	}
}

func TestCHConstraintRejections(t *testing.T) {
	num := Object{Kind: Field, ID: 1, Type: Number}
	for _, n := range []int64{-31, 31} {
		c := CHConfig{Object: num, Constraint: Range, Mask: Identity}
		p := CHParameters{Min: Numeric(-30), Max: Numeric(30)}
		cir, _ := NewCH(c)
		a, _, err := AssignCH(c, p, testInput(Numeric(n)))
		if err != nil {
			t.Fatal(err)
		}
		solve(t, compile(t, cir), a, false)
	}
	c := CHConfig{Object: num, Constraint: Subset, Mask: Identity, Candidates: 2}
	p := CHParameters{Candidates: []Value{Numeric(7), Numeric(9)}}
	cir, _ := NewCH(c)
	a, _, _ := AssignCH(c, p, testInput(Numeric(8)))
	solve(t, compile(t, cir), a, false)
	s := Object{Kind: Field, ID: 2, Type: Bytes, MaxBytes: 8}
	c = CHConfig{Object: s, Constraint: Prefix, Mask: Identity}
	p = CHParameters{Pattern: Text("abcd")}
	cir, _ = NewCH(c)
	for _, v := range []string{"ab", "abce"} {
		a, _, _ := AssignCH(c, p, testInput(Text(v)))
		solve(t, compile(t, cir), a, false)
	}
}

func TestCanonicalBoundaries(t *testing.T) {
	o := Object{Kind: Field, ID: 1, Type: Number}
	c := CHConfig{Object: o, Mask: Identity}
	cir, _ := NewCH(c)
	cs := compile(t, cir)
	for _, n := range []int64{math.MinInt64, math.MaxInt64, 0, -1, 1} {
		a, _, err := AssignCH(c, CHParameters{}, testInput(Numeric(n)))
		if err != nil {
			t.Fatal(err)
		}
		solve(t, cs, a, true)
	}
	a, _, _ := AssignCH(c, CHParameters{}, testInput(Numeric(0)))
	a.Value[1] = 1
	solve(t, cs, a, false)
	a, _, _ = AssignCH(c, CHParameters{}, testInput(Numeric(0)))
	a.Value[0] = new(big.Int).Lsh(big.NewInt(1), 64)
	solve(t, cs, a, false)
	s := Object{Kind: Field, ID: 2, Type: Bytes, MaxBytes: 8}
	c = CHConfig{Object: s, Mask: Identity}
	cir, _ = NewCH(c)
	cs = compile(t, cir)
	a, _, _ = AssignCH(c, CHParameters{}, testInput(Text("a")))
	a.Value[2] = 1
	solve(t, cs, a, false)
	h1, _ := LeafHash(1, 1, 1, s, Text("a"), Int(1))
	h2, _ := LeafHash(1, 1, 1, s, Text("a\x00"), Int(1))
	if h1.Cmp(h2) == 0 {
		t.Fatal("length not bound")
	}
	if _, err := Hash(TagLeaf, new(big.Int).Set(ecc.BN254.ScalarField())); err == nil {
		t.Fatal("noncanonical field accepted")
	}
	if _, _, err := AssignCH(c, CHParameters{}, testInput(Text("123456789"))); err == nil {
		t.Fatal("oversize value accepted")
	}
}

func TestMaskSemanticsAndOverflow(t *testing.T) {
	o := Object{Kind: Field, ID: 1, Type: Number}
	for _, mask := range []MaskKind{Precision, Interval} {
		c := CHConfig{Object: o, Mask: mask}
		shape, err := NewCH(c)
		if err != nil {
			t.Fatal(err)
		}
		cs := compile(t, shape)
		for _, tc := range []struct{ value, lower, upper int64 }{{-18, -20, -15}, {-20, -20, -15}, {-1, -5, 0}, {0, 0, 5}, {13, 10, 15}} {
			p := CHParameters{Quantum: 5}
			a, out, err := AssignCH(c, p, testInput(Numeric(tc.value)))
			if err != nil {
				t.Fatal(err)
			}
			if out[0].Number != tc.lower || mask == Interval && out[1].Number != tc.upper {
				t.Fatal("incorrect floor/interval endpoints", tc, out)
			}
			solve(t, cs, a, true)
		}
		if _, _, err := AssignCH(c, CHParameters{Quantum: 5}, testInput(Numeric(math.MinInt64))); err == nil {
			t.Fatal("lower-bound overflow accepted")
		}
		for _, q := range []uint64{0, 1 << 63} {
			if _, _, err := AssignCH(c, CHParameters{Quantum: q}, testInput(Numeric(1))); err == nil {
				t.Fatal("invalid quantum accepted")
			}
		}
		if mask == Interval {
			if _, _, err := AssignCH(c, CHParameters{Quantum: 1}, testInput(Numeric(math.MaxInt64))); err == nil {
				t.Fatal("upper-bound overflow accepted")
			}
		}
	}
	s := Object{Kind: Field, ID: 2, Type: Bytes, MaxBytes: 8}
	c := CHConfig{Object: s, Mask: PositionMask}
	p := CHParameters{MaskPositions: []bool{false, false, false, false, true, true, true, true}, MaskByte: 'X'}
	out, err := MaskOutput(c, p, Text("20241011"))
	if err != nil || string(out[0].Bytes) != "2024XXXX" {
		t.Fatal("position output mismatch", out, err)
	}
	if _, err := MaskOutput(c, p, Text("123456789")); err == nil {
		t.Fatal("oversize mask input accepted")
	}
	// An eight-byte packed string does not exercise the 31-byte group boundary.
	// Verify exact bytes (including a NUL) across all three groups at max width.
	s.MaxBytes = 64
	c = CHConfig{Object: s, Constraint: Prefix, Mask: Identity}
	bytes := make([]byte, 64)
	for j := range bytes {
		bytes[j] = byte(j)
	}
	a, _, err := AssignCH(c, CHParameters{Pattern: Value{Bytes: bytes[:32]}}, testInput(Value{Bytes: bytes}))
	if err != nil {
		t.Fatal(err)
	}
	shape, _ := NewCH(c)
	solve(t, compile(t, shape), a, true)
}
