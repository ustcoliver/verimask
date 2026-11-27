package verimask

import (
	"math/big"
	"os"
	"path/filepath"
	"testing"
)

func TestPartitionRestoresGlobalDatasetPosition(t *testing.T) {
	schema, data, _, _, cfg := SmokeFixture()
	root := t.TempDir()
	var refs []DatasetCache
	for _, d := range data {
		b, e := BuildBatch(schema, []Dataset{d})
		if e != nil {
			t.Fatal(e)
		}
		dir := filepath.Join(root, "cache", big.NewInt(int64(d.ID)).String())
		if e = os.MkdirAll(filepath.Dir(dir), 0700); e != nil {
			t.Fatal(e)
		}
		meta, e := b.Save(dir)
		if e != nil {
			t.Fatal(e)
		}
		r, e := b.DatasetRoot(0)
		if e != nil {
			t.Fatal(e)
		}
		rel, e := filepath.Rel(root, dir)
		if e != nil {
			t.Fatal(e)
		}
		refs = append(refs, DatasetCache{d.ID, r.String(), len(d.Records), rel, *meta})
	}
	month := filepath.Join(root, "month")
	meta, e := FinalizePartition(month, schema, refs)
	if e != nil {
		t.Fatal(e)
	}
	if e = VerifyPartition(root, month, *meta); e != nil {
		t.Fatal(e)
	}
	shape, e := NewRO(cfg)
	if e != nil {
		t.Fatal(e)
	}
	cs := compile(t, shape)
	for i, d := range data {
		b, e := LoadPartitionDataset(root, month, *meta, i)
		if e != nil {
			t.Fatal(e)
		}
		for ri := range d.Records {
			if e = b.VerifyRecord(0, ri); e != nil {
				t.Fatal(e)
			}
		}
		if _, e = b.Save(filepath.Join(root, "invalid-partial")); e == nil {
			t.Fatal("partial batch saved as complete")
		}
		x, e := AssignRO(cfg, b, 0, 0, Int(2), []*big.Int{b.Root, Int(8), Int(9)}, 0)
		if e != nil {
			t.Fatal(e)
		}
		solve(t, cs, x, true)
		if i == 1 {
			x.AggregatePath.Directions[0] = 0
			solve(t, cs, x, false)
		}
	}
	wrong := *meta
	wrong.Root = "1"
	if _, e = LoadPartitionDataset(root, month, wrong, 0); e == nil {
		t.Fatal("wrong month root accepted")
	}
	wrong = *meta
	wrong.Data.SHA256 = "invalid"
	if _, e = LoadPartitionDataset(root, month, wrong, 0); e == nil {
		t.Fatal("wrong month hash accepted")
	}
}
