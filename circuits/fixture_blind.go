package verimask

import "math/big"

// fixtureBlind reproduces artificial batches for experiments only. The seed
// may be public; it provides no confidentiality and is not used by BuildBatch.
func fixtureBlind(seed []byte, batch uint64) func() (*big.Int, error) {
	seed = append([]byte(nil), seed...)
	var counter uint64
	return func() (*big.Int, error) {
		value := Keccak([]byte("artificial batch fixture"), seed, Word(Int(batch)), Word(Int(counter)))
		counter++
		return new(big.Int).SetBytes(value[:16]), nil
	}
}
