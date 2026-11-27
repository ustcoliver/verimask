package verimask

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	"math/big"
	"slices"
)

func packedCount(widths []int) int {
	n, used := 0, 0
	for _, w := range widths {
		if used+w > packedBits {
			n++
			used = 0
		}
		used += w
	}
	if used > 0 {
		n++
	}
	return n
}
func publicParts(x *CHCircuit) ([]frontend.Variable, []frontend.Variable, []int) {
	full := []frontend.Variable{x.SID, x.Tau, x.Digest, x.Commitment}
	bounded := []frontend.Variable{x.Round, x.ObjectIndex}
	widths := []int{64, 64}
	add := func(v []frontend.Variable, w []int) { bounded = append(bounded, v...); widths = append(widths, w...) }
	switch x.Config.Constraint {
	case Range:
		add(x.Min, []int{64, 1})
		add(x.Max, []int{64, 1})
	case Subset:
		for _, v := range x.Candidates {
			add(v, valueWidths(x.Config.Object))
		}
	case Prefix:
		add(x.Pattern, valueWidths(x.Config.Object))
	}
	if len(x.Quantum) > 0 {
		add(x.Quantum, []int{63})
	}
	if len(x.MaskPositions) > 0 {
		w := make([]int, len(x.MaskPositions))
		for j := range w {
			w[j] = 1
		}
		add(x.MaskPositions, w)
		add(x.MaskByte, []int{8})
	}
	return full, bounded, widths
}

// EncodeCHPublic creates the exact vector used by the verifier. Bounded
// components retain their full declared width; complete Fr elements stay separate.
func EncodeCHPublic(x *CHCircuit) ([]frontend.Variable, error) {
	if x == nil {
		return nil, fmt.Errorf("nil CH")
	}
	shape, err := NewCH(x.Config)
	if err != nil {
		return nil, err
	}
	full, bounded, widths := publicParts(x)
	_, _, expectedWidths := publicParts(shape)
	if !slices.Equal(widths, expectedWidths) {
		return nil, fmt.Errorf("public rule shape mismatch")
	}
	out := make([]frontend.Variable, 0, len(shape.PackedPublic))
	for _, v := range full {
		n, err := canonicalVariable(v)
		if err != nil {
			return nil, err
		}
		out = append(out, n)
	}
	packed, err := compactPackNative(bounded, widths)
	if err != nil {
		return nil, err
	}
	for _, n := range packed {
		out = append(out, n)
	}
	return out, nil
}

// DecodeCHPublic reconstructs the public request view without any secret witness.
// Parsing does not verify a proof or authenticate the request/key/root list.
func DecodeCHPublic(c CHConfig, vector []frontend.Variable) (*CHCircuit, error) {
	x, err := NewCH(c)
	if err != nil {
		return nil, err
	}
	n := len(x.PackedPublic)
	for _, extra := range x.Extra {
		n += len(extra.PackedPublic)
	}
	if len(vector) != n {
		return nil, fmt.Errorf("packed public length mismatch")
	}
	nextExtra := len(x.PackedPublic)
	for i, extra := range x.Extra {
		n := len(extra.PackedPublic)
		decoded, e := DecodeCHPublic(extra.Config, vector[nextExtra:nextExtra+n])
		if e != nil {
			return nil, e
		}
		x.Extra[i] = decoded
		nextExtra += n
	}
	for j, v := range vector[:len(x.PackedPublic)] {
		n, err := canonicalVariable(v)
		if err != nil {
			return nil, err
		}
		x.PackedPublic[j] = n
	}
	x.SID, x.Tau, x.Digest, x.Commitment = x.PackedPublic[0], x.PackedPublic[1], x.PackedPublic[2], x.PackedPublic[3]
	_, _, widths := publicParts(x)
	values, err := compactUnpackNative(x.PackedPublic[4:], widths)
	if err != nil {
		return nil, err
	}
	next := 0
	assign := func(v *frontend.Variable) { *v = values[next]; next++ }
	assign(&x.Round)
	assign(&x.ObjectIndex)
	for _, group := range [][]frontend.Variable{x.Min, x.Max} {
		for j := range group {
			assign(&group[j])
		}
	}
	for _, group := range x.Candidates {
		for j := range group {
			assign(&group[j])
		}
	}
	for _, group := range [][]frontend.Variable{x.Pattern, x.Quantum, x.MaskPositions, x.MaskByte} {
		for j := range group {
			assign(&group[j])
		}
	}
	return x, nil
}

func CHPublicVector(x *CHCircuit) []frontend.Variable {
	v := append([]frontend.Variable{}, x.PackedPublic...)
	for _, extra := range x.Extra {
		v = append(v, extra.PackedPublic...)
	}
	return v
}

func compactUnpackNative(packed []frontend.Variable, widths []int) ([]frontend.Variable, error) {
	if len(packed) != packedCount(widths) {
		return nil, fmt.Errorf("packed word count mismatch")
	}
	out := make([]frontend.Variable, len(widths))
	word := 0
	for start := 0; start < len(widths); {
		end, bits := start, 0
		for end < len(widths) && bits+widths[end] <= packedBits {
			bits += widths[end]
			end++
		}
		n, err := canonicalVariable(packed[word])
		if err != nil || n.BitLen() > bits {
			return nil, fmt.Errorf("noncanonical packed word %d", word)
		}
		for j := end - 1; j >= start; j-- {
			mask := new(big.Int).Sub(new(big.Int).Lsh(big.NewInt(1), uint(widths[j])), big.NewInt(1))
			out[j] = new(big.Int).And(n, mask)
			n.Rsh(n, uint(widths[j]))
		}
		start = end
		word++
	}
	return out, nil
}
