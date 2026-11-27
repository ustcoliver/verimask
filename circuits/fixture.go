package verimask

import "math/big"

// A small, public synthetic workload. Salts/openings still use crypto/rand;
// generated witnesses belong in an evidence directory, not in the source tree.
func SmokeFixture() (Schema, []Dataset, []CHConfig, []CHParameters, ROConfig) {
	cfg := IMTConfig{Schema: 1, FieldDepth: 2, RecordDepth: 1, AttributeDepth: 0, AggregateDepth: 1, DMax: 7}
	fields := []Object{{Kind: Field, ID: 1, Position: 0, Type: Number}, {Kind: Field, ID: 2, Position: 1, Type: Bytes, MaxBytes: 8}, {Kind: Field, ID: 3, Position: 2, Type: Number}}
	attrs := []Object{{Kind: Attribute, ID: 4, Position: 0, Type: Bytes, MaxBytes: 8}}
	schema := Schema{Config: cfg, Fields: fields, Attributes: attrs}
	datasets := []Dataset{
		{ID: 10, Attributes: []Value{Text("EV-A")}, Records: []Record{{ID: 100, Values: []Value{Numeric(-18), Text("20241011"), Numeric(7)}}, {ID: 101, Values: []Value{Numeric(24), Text("20241012"), Numeric(9)}}}},
		{ID: 11, Attributes: []Value{Text("EV-B")}, Records: []Record{{ID: 102, Values: []Value{Numeric(13), Text("20241013"), Numeric(9)}}}},
	}
	ch := []CHConfig{{Schema: 1, Object: fields[0], Constraint: Range, Mask: Precision}, {Schema: 1, Object: fields[1], Constraint: Prefix, Mask: PositionMask}, {Schema: 1, Object: fields[2], Constraint: Subset, Mask: Identity, Candidates: 2}, {Schema: 1, Object: attrs[0], Constraint: Prefix, Mask: ConditionOnly}}
	params := []CHParameters{{Min: Numeric(-30), Max: Numeric(30), Quantum: 5}, {Pattern: Text("2024"), MaskPositions: []bool{false, false, false, false, true, true, true, true}, MaskByte: 'X'}, {Candidates: []Value{Numeric(7), Numeric(9)}}, {Pattern: Text("EV")}}
	ro := ROConfig{IMT: cfg, Objects: append(append([]Object{}, fields...), attrs...), Roots: 3}
	return schema, datasets, ch, params, ro
}

func BatchCHInput(leaf Leaf, sid, tau *big.Int, round, index uint64) (CHInput, error) {
	opening, err := RandomBlind()
	if err != nil {
		return CHInput{}, err
	}
	return CHInput{SID: sid, Tau: tau, Round: round, ObjectIndex: index, DatasetID: leaf.DatasetID, RecordID: leaf.RecordID, Value: leaf.Value, Salt: leaf.Salt, Opening: opening}, nil
}
