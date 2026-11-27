package verimask

import (
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/constraint/solver"
	"github.com/consensys/gnark/frontend"
	"math/big"
	"testing"
)

type numericAuditCircuit struct{ Value [2]frontend.Variable }

func (x *numericAuditCircuit) Define(api frontend.API) error {
	constrainValue(api, Object{Kind: Field, ID: 1, Type: Number}, x.Value[:])
	return nil
}
func TestAuditSignedEncodingBoundaries(t *testing.T) {
	cs := compile(t, &numericAuditCircuit{})
	limit := new(big.Int).Lsh(big.NewInt(1), 63)
	magnitudes := []*big.Int{big.NewInt(0), big.NewInt(1), new(big.Int).Sub(limit, big.NewInt(1)), limit, new(big.Int).Add(limit, big.NewInt(1)), new(big.Int).Sub(new(big.Int).Lsh(big.NewInt(1), 64), big.NewInt(1)), new(big.Int).Sub(fr.Modulus(), big.NewInt(1))}
	signs := []*big.Int{big.NewInt(0), big.NewInt(1), big.NewInt(2), new(big.Int).Sub(fr.Modulus(), big.NewInt(1))}
	for _, m := range magnitudes {
		for _, s := range signs {
			valid := s.Sign() == 0 && m.Cmp(limit) < 0 || s.Cmp(big.NewInt(1)) == 0 && m.Sign() > 0 && m.Cmp(limit) <= 0
			solve(t, cs, &numericAuditCircuit{Value: [2]frontend.Variable{m, s}}, valid)
		}
	}
}

type bytesAuditCircuit struct{ Value [9]frontend.Variable }

func (x *bytesAuditCircuit) Define(api frontend.API) error {
	constrainValue(api, Object{Kind: Field, ID: 1, Type: Bytes, MaxBytes: 8}, x.Value[:])
	return nil
}
func TestAuditUnaryHintCannotBypassConstraints(t *testing.T) {
	cs := compile(t, &bytesAuditCircuit{})
	x := &bytesAuditCircuit{Value: [9]frontend.Variable{2, 0, 0, 0, 0, 0, 0, 0, 0}}
	w, e := frontend.NewWitness(x, fr.Modulus())
	if e != nil {
		t.Fatal(e)
	}
	for _, kind := range []int{0, 1, 2} {
		bad := func(_ *big.Int, in, out []*big.Int) error {
			for _, v := range out {
				v.SetInt64(0)
			}
			if kind == 0 {
				out[1].SetInt64(1)
				out[3].SetInt64(1)
			}
			if kind == 1 {
				out[0].SetInt64(2)
			}
			return nil
		}
		if e = cs.IsSolved(w, solver.OverrideHint(solver.GetHintID(activeHint), bad)); e == nil {
			t.Fatalf("bad hint %d accepted", kind)
		}
	}
}
