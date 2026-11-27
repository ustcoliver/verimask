package verimask

import (
	"math"
	"math/big"
	"os"
	"path/filepath"
	"testing"
)

func TestBatchStorageAndMeasuredConstruction(t *testing.T) {
	schema, data, _, _, cfg := SmokeFixture()
	// Use a larger fixture to measure each construction phase without
	// changing timer semantics or accepting missing phase measurements.
	schema.Config.RecordDepth = 7
	schema.Config.DMax = 13
	cfg.IMT = schema.Config
	values := append([]Value{}, data[0].Records[0].Values...)
	for i := len(data[0].Records); i < 128; i++ {
		data[0].Records = append(data[0].Records, Record{ID: uint64(100 + i), Values: append([]Value{}, values...)})
	}
	data[0].Records[0].Values[0] = Numeric(math.MinInt64)
	b, metrics, err := BuildBatchMeasured(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	if metrics.TotalNS <= 0 || metrics.FieldLeafNS <= 0 || metrics.RemainingNS < 0 {
		t.Fatalf("invalid build timing: %+v", metrics)
	}
	dir := filepath.Join(t.TempDir(), "batch")
	meta, err := b.Save(dir)
	if err != nil {
		t.Fatal(err)
	}
	loaded, err := LoadBatch(dir, *meta)
	if err != nil {
		t.Fatal(err)
	}
	if loaded.Stats() != b.Stats() {
		t.Fatal("persisted node/leaf counts differ")
	}
	for di, d := range data {
		for ri := range d.Records {
			if err = loaded.VerifyRecord(di, ri); err != nil {
				t.Fatal(err)
			}
		}
	}
	leaf, err := loaded.Leaf(0, 0, schema.Fields[0])
	if err != nil || leaf.Value.Number != math.MinInt64 {
		t.Fatal("missing marker/negative boundary changed")
	}
	x, err := AssignRO(cfg, loaded, 0, 0, Int(2), []*big.Int{Int(1), loaded.Root, Int(3)}, 1)
	if err != nil {
		t.Fatal(err)
	}
	c, err := NewRO(cfg)
	if err != nil {
		t.Fatal(err)
	}
	solve(t, compile(t, c), x, true)
	loaded.datasets[0].records[0].leaves[0].Value.Number++
	if loaded.VerifyRecord(0, 0) == nil {
		t.Fatal("modified persisted leaf accepted")
	}
}

func TestBatchPinsRejectCorruptionAndConfigurationMismatch(t *testing.T) {
	schema, data, _, _, _ := SmokeFixture()
	b, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(t.TempDir(), "batch")
	meta, err := b.Save(dir)
	if err != nil {
		t.Fatal(err)
	}
	wrong := *meta
	wrong.Schema.Config.DMax++
	if _, err = LoadBatch(dir, wrong); err == nil {
		t.Fatal("wrong schema accepted")
	}
	wrong = *meta
	wrong.Version++
	if _, err = LoadBatch(dir, wrong); err == nil {
		t.Fatal("wrong version accepted")
	}
	path := filepath.Join(dir, "batch.gob")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	raw[len(raw)/2] ^= 1
	if err = os.WriteFile(path, raw, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = LoadBatch(dir, *meta); err == nil {
		t.Fatal("corrupted tree state accepted")
	}
}
