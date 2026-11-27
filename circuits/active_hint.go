package verimask

import (
	"github.com/consensys/gnark/constraint/solver"
	"math/big"
)

func init() { solver.RegisterHint(activeHint) }
func activeHint(_ *big.Int, in, out []*big.Int) error {
	for j := range out {
		out[j].SetInt64(0)
		if in[0].Cmp(big.NewInt(int64(j))) > 0 {
			out[j].SetInt64(1)
		}
	}
	return nil
}
