package verimask

import (
	"fmt"
	"math/big"

	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	nativeHash "github.com/consensys/gnark-crypto/ecc/bn254/fr/poseidon2"
	"github.com/consensys/gnark/frontend"
	circuitHash "github.com/consensys/gnark/std/hash/poseidon2"
)

// Data-relation and IMT hashes use the pinned BN254 Poseidon2 Merkle-Damgard construction:
// width 2, 6 full rounds, 50 partial rounds, zero IV. A tag is the first field
// element. Canonical tuples have fixed arity for a given circuit configuration.
const (
	TagLeaf = 0x564d0001 + iota
	TagOutput
	TagSessionDigest
	TagFields
	TagAttributes
	TagRecords
	TagDataset
	TagAggregate
	TagPadding
	TagAttributePadding
	TagEmpty
)

func Int(v uint64) *big.Int { return new(big.Int).SetUint64(v) }

func Hash(tag uint64, values ...*big.Int) (*big.Int, error) {
	h := nativeHash.NewMerkleDamgardHasher()
	for _, v := range append([]*big.Int{Int(tag)}, values...) {
		if v == nil || v.Sign() < 0 || v.Cmp(fr.Modulus()) >= 0 {
			return nil, fmt.Errorf("noncanonical field element")
		}
		var b [32]byte
		v.FillBytes(b[:])
		if _, err := h.Write(b[:]); err != nil {
			return nil, err
		}
	}
	return new(big.Int).SetBytes(h.Sum(nil)), nil
}

func hashCircuit(api frontend.API, tag uint64, values ...frontend.Variable) frontend.Variable {
	h, err := circuitHash.New(api)
	if err != nil {
		panic(err)
	}
	h.Write(append([]frontend.Variable{tag}, values...)...)
	return h.Sum()
}

func nodeHash(tag uint64, level int, left, right *big.Int) *big.Int {
	h, err := Hash(tag, Int(uint64(level)), left, right)
	if err != nil {
		panic(err)
	}
	return h
}

func nodeCircuit(api frontend.API, tag uint64, level int, left, right frontend.Variable) frontend.Variable {
	return hashCircuit(api, tag, level, left, right)
}
