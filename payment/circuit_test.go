package payment

import (
	"math/big"
	"os"
	"testing"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark/constraint"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/frontend/cs/r1cs"
	"github.com/consensys/gnark/frontend/cs/scs"
)

func TestPaymentRelations(t *testing.T) {
	for _, a := range []Algorithm{SHA256, Keccak256} {
		t.Run(string(a), func(t *testing.T) {
			var cs constraint.ConstraintSystem
			var err error
			if os.Getenv("VERIMASK_TEST_BACKEND") == "r1cs" {
				cs, err = frontend.Compile(ecc.BN254.ScalarField(), r1cs.NewBuilder, &Circuit{Algorithm: a})
			} else {
				cs, err = frontend.Compile(ecc.BN254.ScalarField(), scs.NewBuilder, &Circuit{Algorithm: a})
			}
			if err != nil {
				t.Fatal(err)
			}
			check := func(c *Circuit, valid bool) {
				t.Helper()
				w, err := frontend.NewWitness(c, ecc.BN254.ScalarField())
				if err != nil {
					t.Fatal(err)
				}
				err = cs.IsSolved(w)
				if valid && err != nil {
					t.Fatal(err)
				}
				if !valid && err == nil {
					t.Fatal("invalid payment relation accepted")
				}
			}
			for _, fill := range []byte{0, 0xff} {
				var token Token
				for i := range token {
					token[i] = fill
				}
				anchor, err := Hash(a, token)
				if err != nil {
					t.Fatal(err)
				}
				fresh := func() *Circuit {
					c, err := Assignment(a, anchor, token)
					if err != nil {
						t.Fatal(err)
					}
					return c
				}
				check(fresh(), true)
				c := fresh()
				c.Anchor[0], c.Anchor[1] = c.Anchor[1], c.Anchor[0]
				check(c, false)
				c = fresh()
				c.Anchor[0] = new(big.Int).Lsh(big.NewInt(1), 128)
				check(c, false)
				c = fresh()
				c.Preimage[0].Val = int(fill) ^ 1
				check(c, false)
				c = fresh()
				c.Preimage[0].Val = 256
				check(c, false)
				other := SHA256
				if a == SHA256 {
					other = Keccak256
				}
				wrong, _ := Hash(other, token)
				c, err = Assignment(a, wrong, token)
				if err != nil {
					t.Fatal(err)
				}
				check(c, false)
			}
		})
	}
}
