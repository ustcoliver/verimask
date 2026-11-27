package verimask

import (
	"math/big"
	"path/filepath"
	"testing"
)

func TestConjunction(t *testing.T) {
	_, _, cs, ps, _ := SmokeFixture()
	c := cs[0]
	c.Additional = []ConditionConfig{{Constraint: Subset, Candidates: 2}, {Constraint: Range}}
	p := ps[0]
	p.Additional = []CHParameters{{Candidates: []Value{Numeric(-18), Numeric(13)}}, {Min: Numeric(-20), Max: Numeric(20)}}
	shape, e := NewCH(c)
	if e != nil {
		t.Fatal(e)
	}
	compiled := compile(t, shape)
	good, _, e := AssignCH(c, p, testInput(Numeric(-18)))
	if e != nil {
		t.Fatal(e)
	}
	solve(t, compiled, good, true)
	for _, n := range []int64{-19, 24, 31} {
		bad, _, e := AssignCH(c, p, testInput(Numeric(n)))
		if e != nil {
			t.Fatal(e)
		}
		solve(t, compiled, bad, false)
	}
	bad, _, _ := AssignCH(c, p, testInput(Numeric(-18)))
	bad.Extra[0].Salt = Int(9)
	solve(t, compiled, bad, false)
	p.Additional[1] = CHParameters{Min: Numeric(20), Max: Numeric(-20)}
	bad, _, _ = AssignCH(c, p, testInput(Numeric(-18)))
	solve(t, compiled, bad, false)
	c.Additional = append(c.Additional, ConditionConfig{Constraint: Range}, ConditionConfig{Constraint: Range})
	if _, e = NewCH(c); e == nil {
		t.Fatal("too many conditions")
	}
	c = cs[1]
	c.Additional = []ConditionConfig{{Constraint: Range}}
	if _, e = NewCH(c); e == nil {
		t.Fatal("wrong type")
	}
}

func TestFourConditionBoundary(t *testing.T) {
	_, _, cs, ps, _ := SmokeFixture()
	c, p := cs[0], ps[0]
	c.Additional = []ConditionConfig{{Constraint: Subset, Candidates: 2}, {Constraint: Range}, {Constraint: Range}}
	p.Additional = []CHParameters{{Candidates: []Value{Numeric(-18), Numeric(13)}}, {Min: Numeric(-20), Max: Numeric(20)}, {Min: Numeric(-100), Max: Numeric(100)}}
	shape, err := NewCH(c)
	if err != nil {
		t.Fatal(err)
	}
	assignment, _, err := AssignCH(c, p, testInput(Numeric(-18)))
	if err != nil {
		t.Fatal(err)
	}
	solve(t, compile(t, shape), assignment, true)
	c.Additional = append(c.Additional, ConditionConfig{Constraint: Range})
	if _, err = NewCH(c); err == nil {
		t.Fatal("fifth condition accepted")
	}
}

func TestStringConjunction(t *testing.T) {
	_, _, cs, ps, _ := SmokeFixture()
	c, p := cs[1], ps[1]
	c.Additional = []ConditionConfig{{Constraint: Subset, Candidates: 2}}
	p.Additional = []CHParameters{{Candidates: []Value{Text("20241011"), Text("19991011")}}}
	shape, err := NewCH(c)
	if err != nil {
		t.Fatal(err)
	}
	compiled := compile(t, shape)
	for _, value := range []string{"20241011", "20241012", "19991011"} {
		assignment, _, err := AssignCH(c, p, testInput(Text(value)))
		if err != nil {
			t.Fatal(err)
		}
		solve(t, compiled, assignment, value == "20241011")
	}
}

func TestConjunctionPublicLengthRejected(t *testing.T) {
	_, _, cs, ps, _ := SmokeFixture()
	c, p := cs[0], ps[0]
	c.Additional = []ConditionConfig{{Constraint: Subset, Candidates: 2}}
	p.Additional = []CHParameters{{Candidates: []Value{Numeric(-18), Numeric(13)}}}
	x, _, err := AssignCH(c, p, testInput(Numeric(-18)))
	if err != nil {
		t.Fatal(err)
	}
	vector := CHPublicVector(x)
	if _, err = DecodeCHPublic(c, vector); err != nil {
		t.Fatal(err)
	}
	// Includes the exact single-condition length, which used to bypass the
	// combined length check and panic while slicing the additional block.
	for n := 0; n < len(vector); n++ {
		if _, err = DecodeCHPublic(c, vector[:n]); err == nil {
			t.Fatalf("accepted prefix length %d", n)
		}
	}
	if _, err = DecodeCHPublic(c, append(vector, Int(0))); err == nil {
		t.Fatal("extra public word accepted")
	}
}

func TestConjunctionProofIO(t *testing.T) {
	_, _, cs, ps, roConfig := SmokeFixture()
	c := cs[0]
	c.Additional = []ConditionConfig{{Constraint: Subset, Candidates: 2}}
	p := ps[0]
	p.Additional = []CHParameters{{Candidates: []Value{Numeric(-18), Numeric(13)}}}
	for _, backend := range []string{"groth16", "plonk"} {
		t.Run(backend, func(t *testing.T) {
			shape, _ := NewCH(c)
			s, e := TestSetup(backend, shape)
			if e != nil {
				t.Fatal(e)
			}
			dir := t.TempDir()
			suiteDir := filepath.Join(dir, "suite")
			m, e := s.Save(suiteDir)
			if e != nil {
				t.Fatal(e)
			}
			if m.CircuitVersion != 3 {
				t.Fatal("wrong relation version")
			}
			s, e = LoadSuite(suiteDir, shape)
			if e != nil {
				t.Fatal(e)
			}
			a, _, e := AssignCH(c, p, testInput(Numeric(-18)))
			if e != nil {
				t.Fatal(e)
			}
			proof, e := s.Prove(a)
			if e != nil {
				t.Fatal(e)
			}
			kd := filepath.Join(dir, "keys")
			ref, e := s.SaveVerifier(kd, shape)
			if e != nil {
				t.Fatal(e)
			}
			v, e := LoadPublicVerifier(kd, shape, ref)
			if e != nil {
				t.Fatal(e)
			}
			pd := filepath.Join(dir, "public")
			files, e := proof.SavePublic(pd)
			if e != nil {
				t.Fatal(e)
			}
			read, e := v.LoadProof(pd, files)
			if e != nil {
				t.Fatal(e)
			}
			ch, e := read.CHPublic(c)
			if e != nil {
				t.Fatal(e)
			}
			ro, _ := NewRO(roConfig)
			ro.Tau = Int(456)
			roots := []*big.Int{Int(1), Int(2), Int(3)}
			for j := range ro.Roots {
				ro.Roots[j] = roots[j]
			}
			for j := range ro.Digests {
				ro.Digests[j] = Int(0)
			}
			ro.Digests[0] = ch.Digest
			if e = CheckRequest(ch, ro, 0, c, p, roConfig, roots, Int(123), Int(456), 1, 2); e != nil {
				t.Fatal(e)
			}
			wrong := p
			wrong.Additional = []CHParameters{{Candidates: []Value{Numeric(-19), Numeric(13)}}}
			if CheckRequest(ch, ro, 0, c, wrong, roConfig, roots, Int(123), Int(456), 1, 2) == nil {
				t.Fatal("different conjunction request accepted")
			}
		})
	}
}
