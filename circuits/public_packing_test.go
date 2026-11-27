package verimask

import (
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/frontend"
	"math/big"
	"testing"
)

func TestPackedPublicCodecAndReceiver(t *testing.T) {
	schema, data, configs, params, roConfig := SmokeFixture()
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	sid, tau := Int(123), Int(456)
	roots := []*big.Int{batch.Root, Int(8), Int(9)}
	ro, err := AssignRO(roConfig, batch, 0, 0, tau, roots, 0)
	if err != nil {
		t.Fatal(err)
	}
	for j, cfg := range configs {
		leaf, err := batch.Leaf(0, 0, cfg.Object)
		if err != nil {
			t.Fatal(err)
		}
		in, err := BatchCHInput(leaf, sid, tau, 1, uint64(j))
		if err != nil {
			t.Fatal(err)
		}
		ch, _, err := AssignCH(cfg, params[j], in)
		if err != nil {
			t.Fatal(err)
		}
		witness, err := frontend.NewWitness(ch, fr.Modulus())
		if err != nil {
			t.Fatal(err)
		}
		public, err := witness.Public()
		if err != nil {
			t.Fatal(err)
		}
		vector := public.Vector().(fr.Vector)
		words := make([]frontend.Variable, len(vector))
		for k, v := range vector {
			words[k] = v
		}
		decoded, err := DecodeCHPublic(cfg, words)
		if err != nil {
			t.Fatal(err)
		}
		encoded, err := EncodeCHPublic(decoded)
		if err != nil || compareVector(encoded, words) != nil {
			t.Fatal("public codec mismatch", err)
		}
		if err := CheckRequest(decoded, ro, j, cfg, params[j], roConfig, roots, sid, tau, 1, uint64(j)); err != nil {
			t.Fatal(err)
		}
		// Convenience fields are private witnesses, never an alternative public input.
		decoded.SID, decoded.Round, decoded.Min, decoded.Pattern = 999, 999, nil, nil
		if err := CheckRequest(decoded, ro, j, cfg, params[j], roConfig, roots, sid, tau, 1, uint64(j)); err != nil {
			t.Fatal("receiver trusts private view", err)
		}
		decoded.PackedPublic[4] = new(big.Int).Add(decoded.PackedPublic[4].(*big.Int), Int(1))
		if err := CheckRequest(decoded, ro, j, cfg, params[j], roConfig, roots, sid, tau, 1, uint64(j)); err == nil {
			t.Fatal("changed packed request accepted")
		}
		shape, _ := NewCH(cfg)
		cs := compile(t, shape)
		// Every packed word is bound, including the low bits carrying rule metadata.
		for k := range ch.PackedPublic {
			old := ch.PackedPublic[k]
			n, _ := canonicalVariable(old)
			ch.PackedPublic[k] = new(big.Int).Add(n, Int(1))
			solve(t, cs, ch, false)
			ch.PackedPublic[k] = old
		}
	}
}

func TestPackedPublicBoundaries(t *testing.T) {
	for _, capacity := range []int{8, 31, 32, 64} {
		cfg := CHConfig{Schema: 1, Object: Object{Kind: Field, ID: 1, Type: Bytes, MaxBytes: capacity}, Constraint: Prefix, Mask: PositionMask}
		positions := make([]bool, capacity)
		for j := range positions {
			positions[j] = j%2 == 1
		}
		p := CHParameters{Pattern: Text("a"), MaskPositions: positions, MaskByte: 0xff}
		bytes := make([]byte, capacity)
		bytes[0] = 'a'
		for j := 1; j < capacity; j++ {
			bytes[j] = byte(j * 37)
		}
		in := testInput(Value{Bytes: bytes})
		in.Round, in.ObjectIndex = ^uint64(0), ^uint64(0)
		in.SID = new(big.Int).Sub(fr.Modulus(), Int(1))
		ch, _, err := AssignCH(cfg, p, in)
		if err != nil {
			t.Fatal(err)
		}
		decoded, err := DecodeCHPublic(cfg, ch.PackedPublic)
		if err != nil {
			t.Fatal(err)
		}
		encoded, err := EncodeCHPublic(decoded)
		if err != nil || compareVector(encoded, ch.PackedPublic) != nil {
			t.Fatal("boundary round trip", err)
		}
		shape, _ := NewCH(cfg)
		solve(t, compile(t, shape), ch, true)
		// Decoding rejects excess bits in the last word instead of truncating them.
		_, _, widths := publicParts(ch)
		used := 0
		for _, w := range widths {
			if used+w > packedBits {
				used = 0
			}
			used += w
		}
		bad := append([]frontend.Variable{}, ch.PackedPublic...)
		bad[len(bad)-1] = new(big.Int).Lsh(Int(1), uint(used))
		if _, err := DecodeCHPublic(cfg, bad); err == nil {
			t.Fatal("excess packed bits accepted")
		}
		if _, err := DecodeCHPublic(cfg, ch.PackedPublic[:len(ch.PackedPublic)-1]); err == nil {
			t.Fatal("short vector accepted")
		}
		bad[0] = fr.Modulus()
		if _, err := DecodeCHPublic(cfg, bad); err == nil {
			t.Fatal("noncanonical field accepted")
		}
		p.MaskPositions = p.MaskPositions[:capacity-1]
		if _, _, err := AssignCH(cfg, p, in); err == nil {
			t.Fatal("short mask accepted")
		}
	}
}
