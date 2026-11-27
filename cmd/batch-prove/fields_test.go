package main

import (
	"encoding/gob"
	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/frontend/cs/r1cs"
	verimask "github.com/ustcoliver/verimask/circuits"
	"math/big"
	"os"
	"path/filepath"
	"testing"
)

func TestMain(m *testing.M) {
	gob.Register(&big.Int{})
	os.Exit(m.Run())
}

func fieldFixture(t *testing.T) (selection, *verimask.Batch) {
	t.Helper()
	s := selection{Complete: true, Schema: verimask.Schema{Config: verimask.IMTConfig{Schema: 1, FieldDepth: 5, RecordDepth: 17, AttributeDepth: 3, AggregateDepth: 9, DMax: 32}}, FieldBounds: map[int][2]int64{}}
	values := []verimask.Value{}
	for i := 0; i < 22; i++ {
		s.Schema.Fields = append(s.Schema.Fields, verimask.Object{Kind: verimask.Field, ID: uint64(i + 1), Position: i, Type: verimask.Number})
		s.FieldBounds[i] = [2]int64{-9000000000000000, 9000000000000000}
		values = append(values, verimask.Numeric(int64(i)))
	}
	values[6] = verimask.Numeric(3000000000000000)
	values[4] = verimask.Numeric(123400000000)
	values[5] = verimask.Numeric(-123400000000)
	attrs := []verimask.Value{}
	for i := 0; i < 6; i++ {
		s.Schema.Attributes = append(s.Schema.Attributes, verimask.Object{Kind: verimask.Attribute, ID: uint64(101 + i), Position: i, Type: verimask.Bytes, MaxBytes: 4})
		attrs = append(attrs, verimask.Text("EV"))
	}
	s.RequestedFields = []int{6, 4, 5}
	for i := 0; i < 22; i++ {
		if i != 6 && i != 4 && i != 5 {
			s.RequestedFields = append(s.RequestedFields, i)
		}
	}
	b, e := verimask.BuildBatch(s.Schema, []verimask.Dataset{{ID: 1, Attributes: attrs, Records: []verimask.Record{{ID: 1, Values: values}}}})
	if e != nil {
		t.Fatal(e)
	}
	s.Roots = []string{b.Root.String()}
	for i := 1; i < 13; i++ {
		s.Roots = append(s.Roots, big.NewInt(int64(i)).String())
	}
	s.Records = []selectedRecord{{DatasetID: 1, RecordID: 1, Type: "EV", Speed: values[6].Number, Latitude: values[4].Number, Longitude: values[5].Number}}
	return s, b
}

func TestProjectionKeepsActualJointRelation(t *testing.T) {
	s, b := fieldFixture(t)
	c, e := configuration(s)
	if e != nil {
		t.Fatal(e)
	}
	x := prepared{Selection: s.Records[0]}
	for _, o := range c.RO.Objects {
		leaf, e := b.Leaf(0, 0, o)
		if e != nil {
			t.Fatal(e)
		}
		x.Leaves = append(x.Leaves, leaf)
	}
	x.RO, e = verimask.AssignRO(c.RO, b, 0, 0, verimask.Int(0), c.Roots, 0)
	if e != nil {
		t.Fatal(e)
	}
	all := t.TempDir()
	saveInput(all, 0, x)
	for _, k := range []int{3, 12, 22} {
		selected := s
		selected.RequestedFields = s.RequestedFields[:k]
		out := filepath.Join(t.TempDir(), "prepared")
		projectInputs(selected, all, out)
		f, e := os.Open(filepath.Join(out, "0000.gob"))
		if e != nil {
			t.Fatal(e)
		}
		var p prepared
		e = gob.NewDecoder(f).Decode(&p)
		f.Close()
		if e != nil {
			t.Fatal(e)
		}
		shape, e := verimask.NewRO(p.RO.Config)
		if e != nil {
			t.Fatal(e)
		}
		cs, e := frontend.Compile(ecc.BN254.ScalarField(), r1cs.NewBuilder, shape)
		if e != nil {
			t.Fatal(e)
		}
		w, e := frontend.NewWitness(p.RO, ecc.BN254.ScalarField())
		if e != nil {
			t.Fatal(e)
		}
		if e = cs.IsSolved(w); e != nil {
			t.Fatalf("%d-field projected RO does not satisfy the real relation: %v", k, e)
		}
		originalDigest := p.RO.Digests[1]
		p.RO.Digests[1] = new(big.Int).Add(val(originalDigest), big.NewInt(1))
		bad, e := frontend.NewWitness(p.RO, ecc.BN254.ScalarField())
		if e != nil {
			t.Fatal(e)
		}
		if cs.IsSolved(bad) == nil {
			t.Fatal("altered field digest accepted")
		}
		p.RO.Digests[1] = originalDigest
		if len(p.Leaves) != k+1 {
			t.Fatal("wrong CH/RO object coverage")
		}
		if k == 22 {
			ch, e := verimask.NewCH(c.CH[22])
			if e != nil {
				t.Fatal(e)
			}
			in, e := verimask.BatchCHInput(p.Leaves[22], verimask.Int(5), verimask.Int(7), 1, 45)
			if e != nil {
				t.Fatal(e)
			}
			assigned, _, e := verimask.AssignCH(c.CH[22], c.Params[22], in)
			if e != nil {
				t.Fatal(e)
			}
			cs, e := frontend.Compile(ecc.BN254.ScalarField(), r1cs.NewBuilder, ch)
			if e != nil {
				t.Fatal(e)
			}
			w, e := frontend.NewWitness(assigned, ecc.BN254.ScalarField())
			if e != nil {
				t.Fatal(e)
			}
			if e = cs.IsSolved(w); e != nil {
				t.Fatal(e)
			}
		}
	}
}

func TestRejectDuplicateFields(t *testing.T) {
	s, _ := fieldFixture(t)
	s.RequestedFields = []int{6, 4, 5, 6}
	if _, e := configuration(s); e == nil {
		t.Fatal("duplicate fields accepted")
	}
}
