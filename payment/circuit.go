package payment

import (
	"fmt"
	"math/big"

	"github.com/consensys/gnark/frontend"
	circuitHash "github.com/consensys/gnark/std/hash"
	"github.com/consensys/gnark/std/hash/sha2"
	"github.com/consensys/gnark/std/hash/sha3"
	"github.com/consensys/gnark/std/math/uints"
)

// Circuit proves one adjacent payment-chain relation. Algorithm is fixed when
// compiling and must be bound to trusted key metadata by the protocol layer.
type Circuit struct {
	Anchor    [2]frontend.Variable `gnark:",public"`
	Preimage  [32]uints.U8
	Algorithm Algorithm `gnark:"-"`
}

func (c *Circuit) Define(api frontend.API) error {
	if err := c.Algorithm.Validate(); err != nil {
		return err
	}
	var h circuitHash.BinaryFixedLengthHasher
	var err error
	if c.Algorithm == SHA256 {
		h, err = sha2.New(api)
	} else {
		h, err = sha3.NewLegacyKeccak256(api)
	}
	if err != nil {
		return err
	}
	h.Write(uints.NewU8Array([]byte{0x56, 0x4d, 0x00, 0x0c}))
	h.Write(c.Preimage[:])
	digest := h.Sum()
	for limb := 0; limb < 2; limb++ {
		var n frontend.Variable = 0
		for _, b := range digest[limb*16 : (limb+1)*16] {
			n = api.Add(api.Mul(n, 256), b.Val)
		}
		api.AssertIsEqual(n, c.Anchor[limb])
	}
	return nil
}

func Assignment(a Algorithm, anchor, preimage Token) (*Circuit, error) {
	if err := a.Validate(); err != nil {
		return nil, err
	}
	c := &Circuit{Algorithm: a, Anchor: [2]frontend.Variable{
		new(big.Int).SetBytes(anchor[:16]),
		new(big.Int).SetBytes(anchor[16:]),
	}}
	copy(c.Preimage[:], uints.NewU8Array(preimage[:]))
	return c, nil
}

// CheckPublicInputs compares the actual verified public vector with the trusted
// full-width anchor. It does not verify a proof or establish the key's identity.
func CheckPublicInputs(inputs []*big.Int, anchor Token) error {
	if len(inputs) != 2 {
		return fmt.Errorf("payment public input count differs")
	}
	for _, n := range inputs {
		if n == nil || n.Sign() < 0 || n.BitLen() > 128 {
			return fmt.Errorf("noncanonical payment anchor limb")
		}
	}
	if inputs[0].Cmp(new(big.Int).SetBytes(anchor[:16])) != 0 ||
		inputs[1].Cmp(new(big.Int).SetBytes(anchor[16:])) != 0 {
		return fmt.Errorf("payment anchor differs")
	}
	return nil
}
