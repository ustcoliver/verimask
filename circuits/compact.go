package verimask

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	"math/big"
)

// EncodingVersion separates the compact layout from the original expanded tuples.
// Fixed-width items are packed without truncation or reduction modulo Fr.
const EncodingVersion uint64 = 2
const packedBits = 248

// Existing constant metadata plus capacity/position/mask have fixed-width disjoint slots.
func compactMeta(schema uint64, o Object, mask uint64) *big.Int {
	values := []uint64{EncodingVersion, schema, uint64(o.Kind), o.ID, uint64(o.Type), uint64(o.MaxBytes), uint64(o.Position), mask}
	widths := []uint{8, 64, 8, 64, 8, 7, 21, 8}
	r := new(big.Int)
	for i, v := range values {
		r.Lsh(r, widths[i])
		r.Add(r, new(big.Int).SetUint64(v))
	}
	return r
}
func valueWidths(o Object) []int {
	if o.Type == Number {
		return []int{64, 1}
	}
	w := []int{7}
	for i := 0; i < o.MaxBytes; i++ {
		w = append(w, 8)
	}
	return w
}

// Whole bounded items are greedily packed into <=248 bits; no item is truncated or reduced modulo Fr.
func compactPackCircuit(api frontend.API, v []frontend.Variable, w []int) []frontend.Variable {
	if len(v) != len(w) {
		panic("packing shape")
	}
	var out []frontend.Variable
	acc := frontend.Variable(0)
	used := 0
	for i, width := range w {
		if used+width > packedBits {
			out = append(out, acc)
			acc = 0
			used = 0
		}
		acc = api.Add(api.Mul(acc, new(big.Int).Lsh(big.NewInt(1), uint(width))), v[i])
		used += width
	}
	if used > 0 {
		out = append(out, acc)
	}
	return out
}
func compactPackNative(v []frontend.Variable, w []int) ([]*big.Int, error) {
	if len(v) != len(w) {
		return nil, fmt.Errorf("packing shape")
	}
	var out []*big.Int
	acc := new(big.Int)
	used := 0
	for i, width := range w {
		n, e := canonicalVariable(v[i])
		if e != nil || n.BitLen() > width {
			return nil, fmt.Errorf("invalid packed item %d", i)
		}
		if used+width > packedBits {
			out = append(out, acc)
			acc = new(big.Int)
			used = 0
		}
		acc.Lsh(acc, uint(width))
		acc.Add(acc, n)
		used += width
	}
	if used > 0 {
		out = append(out, acc)
	}
	return out, nil
}
func compactLeafCircuit(api frontend.API, c CHConfig, x *CHCircuit) frontend.Variable {
	v := []frontend.Variable{x.DatasetID, x.RecordID}
	v = append(v, x.Value...)
	v = append(v, x.Salt)
	w := append([]int{64, 64}, valueWidths(c.Object)...)
	w = append(w, 128)
	words := append([]frontend.Variable{compactMeta(c.Schema, c.Object, 0)}, compactPackCircuit(api, v, w)...)
	return hashCircuit(api, TagLeaf, words...)
}
func compactOutputCircuit(api frontend.API, c CHConfig, x *CHCircuit) frontend.Variable {
	v := []frontend.Variable{x.Round, x.ObjectIndex}
	w := []int{64, 64}
	v = append(v, x.Output...)
	if c.Mask != ConditionOnly {
		w = append(w, valueWidths(c.Object)...)
		if c.Mask == Interval {
			w = append(w, valueWidths(c.Object)...)
		}
	}
	v = append(v, x.Opening)
	w = append(w, 128)
	words := []frontend.Variable{compactMeta(c.Schema, c.Object, uint64(c.Mask)), x.SID}
	words = append(words, compactPackCircuit(api, v, w)...)
	return hashCircuit(api, TagOutput, words...)
}
func compactLeafNative(schema, did, rid uint64, o Object, value Value, salt *big.Int) (*big.Int, error) {
	if o.Kind == Attribute && rid != 0 {
		return nil, fmt.Errorf("attribute record ID")
	}
	a, e := o.Assignment(value)
	if e != nil {
		return nil, e
	}
	v := append([]frontend.Variable{did, rid}, a...)
	v = append(v, salt)
	w := append([]int{64, 64}, valueWidths(o)...)
	w = append(w, 128)
	packed, e := compactPackNative(v, w)
	if e != nil {
		return nil, e
	}
	return Hash(TagLeaf, append([]*big.Int{compactMeta(schema, o, 0)}, packed...)...)
}
func compactOutputNative(c CHConfig, in CHInput, out []Value) (*big.Int, error) {
	if e := c.Validate(); e != nil {
		return nil, e
	}
	want := 1
	if c.Mask == ConditionOnly {
		want = 0
	}
	if c.Mask == Interval {
		want = 2
	}
	if len(out) != want {
		return nil, fmt.Errorf("output count")
	}
	if _, e := canonicalVariable(in.SID); e != nil {
		return nil, e
	}
	v := []frontend.Variable{in.Round, in.ObjectIndex}
	w := []int{64, 64}
	for _, value := range out {
		a, e := c.Object.Assignment(value)
		if e != nil {
			return nil, e
		}
		v = append(v, a...)
		w = append(w, valueWidths(c.Object)...)
	}
	v = append(v, in.Opening)
	w = append(w, 128)
	packed, e := compactPackNative(v, w)
	if e != nil {
		return nil, e
	}
	words := append([]*big.Int{compactMeta(c.Schema, c.Object, uint64(c.Mask)), in.SID}, packed...)
	return Hash(TagOutput, words...)
}
