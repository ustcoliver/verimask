package verimask

import (
	"math/big"
	"testing"
)

func TestJointAuthentication(t *testing.T) {
	schema, data, _, _, cfg := SmokeFixture()
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	cir, err := NewRO(cfg)
	if err != nil {
		t.Fatal(err)
	}
	cs := compile(t, cir)
	roots := []*big.Int{Int(9), batch.Root, Int(10)}
	fresh := func(di, ri int) *ROCircuit {
		x, err := AssignRO(cfg, batch, di, ri, Int(456), roots, 1)
		if err != nil {
			t.Fatal(err)
		}
		return x
	}
	for _, pair := range [][2]int{{0, 0}, {0, 1}, {1, 0}} {
		solve(t, cs, fresh(pair[0], pair[1]), true)
	}
	mutations := map[string]func(*ROCircuit){
		"root_index_out_of_range": func(x *ROCircuit) { x.RootIndex = 3 },
		"wrong_selected_root":     func(x *ROCircuit) { x.RootIndex = 0 },
		"session":                 func(x *ROCircuit) { x.Tau = 457 },
		"dataset_metadata":        func(x *ROCircuit) { x.DatasetID = 11 },
		"nonboolean_direction":    func(x *ROCircuit) { x.RecordPath.Directions[0] = 2 },
		"field_position":          func(x *ROCircuit) { x.ObjectPaths[0].Directions[0] = 1 },
		"padding":                 func(x *ROCircuit) { x.Padding.Siblings[0] = 1 },
		"root_list":               func(x *ROCircuit) { x.Roots[1] = 1 },
		"wrong_node_type":         func(x *ROCircuit) { x.EntryRoot = x.RecordTreeRoot },
		"cross_record": func(x *ROCircuit) {
			other := fresh(0, 1)
			x.Leaves[1] = other.Leaves[1]
			x.Digests[1] = other.Digests[1]
			x.ObjectPaths[1] = other.ObjectPaths[1]
		},
		"cross_dataset_attribute": func(x *ROCircuit) {
			other := fresh(1, 0)
			x.Leaves[3] = other.Leaves[3]
			x.Digests[3] = other.Digests[3]
			x.ObjectPaths[3] = other.ObjectPaths[3]
		},
	}
	for name, mutate := range mutations {
		t.Run(name, func(t *testing.T) { a := fresh(0, 0); mutate(a); solve(t, cs, a, false) })
	}
}

func TestAttributeOnlyAndSingleRoot(t *testing.T) {
	schema, data, _, _, cfg := SmokeFixture()
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	cfg.Objects = append([]Object{}, schema.Attributes...)
	cfg.Roots = 1
	c, err := NewRO(cfg)
	if err != nil {
		t.Fatal(err)
	}
	a, err := AssignRO(cfg, batch, 0, 0, Int(2), []*big.Int{batch.Root}, 0)
	if err != nil {
		t.Fatal(err)
	}
	solve(t, compile(t, c), a, true)
}

func TestSparseDepthAndConfiguration(t *testing.T) {
	schema, data, _, _, cfg := SmokeFixture()
	schema.Config.DMax = 20
	cfg.IMT = schema.Config
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	if len(batch.padding.Siblings) != schema.Config.PaddingDepth() || len(batch.datasets) != 2 || len(batch.datasets[0].records) != 2 {
		t.Fatal("padding expands records")
	}
	a, err := AssignRO(cfg, batch, 0, 0, Int(2), []*big.Int{batch.Root, Int(1), Int(2)}, 0)
	if err != nil {
		t.Fatal(err)
	}
	c, _ := NewRO(cfg)
	solve(t, compile(t, c), a, true)
	schema.Config.DMax = 2
	if _, err := BuildBatch(schema, data); err == nil {
		t.Fatal("negative padding accepted")
	}
}

func TestProofLinkAndOpening(t *testing.T) {
	schema, data, ch, params, cfg := SmokeFixture()
	b, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	sid, tau := Int(123), Int(456)
	ro, err := AssignRO(cfg, b, 0, 0, tau, []*big.Int{b.Root, Int(8), Int(9)}, 0)
	if err != nil {
		t.Fatal(err)
	}
	for j, c := range ch {
		leaf, err := b.Leaf(0, 0, c.Object)
		if err != nil {
			t.Fatal(err)
		}
		in, err := BatchCHInput(leaf, sid, tau, 1, uint64(j))
		if err != nil {
			t.Fatal(err)
		}
		a, out, err := AssignCH(c, params[j], in)
		if err != nil {
			t.Fatal(err)
		}
		if err := CheckLink(a, ro, j, sid, tau, 1, uint64(j)); err != nil {
			t.Fatal(err)
		}
		roots := []*big.Int{b.Root, Int(8), Int(9)}
		if err := CheckRequest(a, ro, j, c, params[j], cfg, roots, sid, tau, 1, uint64(j)); err != nil {
			t.Fatal(err)
		}
		if err := CheckRequest(a, ro, j, c, params[j], cfg, []*big.Int{Int(1), Int(8), Int(9)}, sid, tau, 1, uint64(j)); err == nil {
			t.Fatal("different endorsed root list accepted")
		}
		changedParams := params[j]
		switch c.Constraint {
		case Range:
			changedParams.Min = Numeric(-31)
		case Subset:
			changedParams.Candidates = []Value{Numeric(8), Numeric(9)}
		case Prefix:
			changedParams.Pattern = Text("wrong")
		}
		if err := CheckRequest(a, ro, j, c, changedParams, cfg, roots, sid, tau, 1, uint64(j)); err == nil {
			t.Fatal("different request rule accepted")
		}
		originalDigest := ro.Digests[j]
		ro.Digests[j] = "not an integer"
		if err := CheckLink(a, ro, j, sid, tau, 1, uint64(j)); err == nil {
			t.Fatal("malformed digest accepted")
		}
		ro.Digests[j] = originalDigest
		if err := CheckLink(a, ro, j, sid, tau, 2, uint64(j)); err == nil {
			t.Fatal("wrong round accepted")
		}
		if err := CheckLink(a, ro, j, Int(124), tau, 1, uint64(j)); err == nil {
			t.Fatal("wrong session accepted")
		}
		expected := a.Commitment.(*big.Int)
		in.Opening = new(big.Int).Add(in.Opening, Int(1))
		changed, err := OutputCommitment(c, in, out)
		if err != nil || expected.Cmp(changed) == 0 {
			t.Fatal("opening not bound")
		}
	}
}
