package verimask

import (
	"bytes"
	"testing"
)

func TestArtificialBatchReuse(t *testing.T) {
	schema, data, _, _, _ := SmokeFixture()
	seed := bytes.Repeat([]byte{7}, 32)
	one, err := buildBatchWithBlind(schema, data, fixtureBlind(seed, 0))
	if err != nil {
		t.Fatal(err)
	}
	two, err := buildBatchWithBlind(schema, data, fixtureBlind(seed, 0))
	if err != nil || one.Root.Cmp(two.Root) != 0 {
		t.Fatal("reusing one artificial batch must retain its root", err)
	}
	for dataset := range data {
		for record := range data[dataset].Records {
			for _, object := range schema.Fields {
				a, _ := one.Leaf(dataset, record, object)
				b, _ := two.Leaf(dataset, record, object)
				if a.Salt.Cmp(b.Salt) != 0 || a.Hash.Cmp(b.Hash) != 0 {
					t.Fatal("same batch retained different leaf authentication values")
				}
			}
		}
	}
	other, err := buildBatchWithBlind(schema, data, fixtureBlind(seed, 1))
	if err != nil || other.Root.Cmp(one.Root) == 0 {
		t.Fatal("different artificial batches must use different authentication values", err)
	}
}

func TestFixtureConfirmationBeforeDelivery(t *testing.T) {
	for _, window := range []uint64{0, 10, 40, 90, 100} {
		got, err := (ProtocolOptions{ConfirmWindow: window}).confirmationWindow()
		if err != nil || got == 0 || got > 100 {
			t.Fatalf("valid fixture confirmation window %d rejected: %v", window, err)
		}
	}
	for _, window := range []uint64{101, 600, 900} {
		if _, err := (ProtocolOptions{ConfirmWindow: window}).confirmationWindow(); err == nil {
			t.Fatalf("confirmation window %d after first delivery accepted", window)
		}
	}
}

