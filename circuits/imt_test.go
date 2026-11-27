package verimask

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestIMTDepthValidation(t *testing.T) {
	for _, depth := range []int{-1, 0, 65} {
		c := IMTConfig{DMax: depth}
		if err := c.Validate(); err == nil || err.Error() != "d_max must be 1..64" {
			t.Fatalf("DMax=%d: expected direct range rejection, got %v", depth, err)
		}
	}
	for _, depth := range []int{1, 64} {
		if err := (IMTConfig{DMax: depth}).Validate(); err != nil {
			t.Fatalf("DMax=%d: valid boundary rejected: %v", depth, err)
		}
	}
	var missing IMTConfig
	if err := json.Unmarshal([]byte(`{"schema":1,"field_depth":2,"record_depth":1,"aggregate_depth":1}`), &missing); err != nil {
		t.Fatal(err)
	}
	if err := missing.Validate(); err == nil || err.Error() != "d_max must be 1..64" {
		t.Fatalf("missing d_max: expected direct range rejection, got %v", err)
	}
	missing.DMax = 4 // These component depths require at least 2+1+1+1=5.
	if err := missing.Validate(); err == nil || !strings.Contains(err.Error(), "at least 5") {
		t.Fatalf("insufficient complete depth: expected minimum-depth rejection, got %v", err)
	}
	missing.DMax = 5
	if err := missing.Validate(); err != nil {
		t.Fatal("minimum valid complete depth rejected:", err)
	}
}
