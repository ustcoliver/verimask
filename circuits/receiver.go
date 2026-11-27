package verimask

import (
	"fmt"
	"math/big"
	"reflect"

	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/frontend"
)

// Check native public inputs before constructing a witness: gnark's conversion
// reduces integers modulo Fr and must not silently normalize receiver metadata.
func canonicalVariable(v frontend.Variable) (*big.Int, error) {
	var n *big.Int
	switch x := v.(type) {
	case *big.Int:
		if x != nil {
			n = new(big.Int).Set(x)
		}
	case big.Int:
		n = new(big.Int).Set(&x)
	case fr.Element:
		n = new(big.Int)
		x.BigInt(n)
	default:
		if v != nil {
			r := reflect.ValueOf(v)
			switch r.Kind() {
			case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
				n = big.NewInt(r.Int())
			case reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64:
				n = new(big.Int).SetUint64(r.Uint())
			}
		}
	}
	if n == nil || n.Sign() < 0 || n.Cmp(fr.Modulus()) >= 0 {
		return nil, fmt.Errorf("unsupported or noncanonical public input")
	}
	return n, nil
}

func compareVariables(a, b frontend.Variable) error {
	va, err := canonicalVariable(a)
	if err != nil {
		return err
	}
	vb, err := canonicalVariable(b)
	if err != nil {
		return err
	}
	if va.Cmp(vb) != 0 {
		return fmt.Errorf("public inputs differ")
	}
	return nil
}

func compareVector(a, b []frontend.Variable) error {
	if len(a) != len(b) {
		return fmt.Errorf("public input shape differs")
	}
	for j := range a {
		if err := compareVariables(a[j], b[j]); err != nil {
			return err
		}
	}
	return nil
}

// CheckRequest checks agreement with the receiver's trusted request and DC root
// list. It complements cryptographic verification; it does not authenticate a
// root list or verify a proof itself. The same checked public inputs must be used
// for Suite.Verify. Expected configurations select the trusted key/descriptor.
func CheckRequest(ch *CHCircuit, ro *ROCircuit, slot int, expectedCH CHConfig, parameters CHParameters, expectedRO ROConfig, roots []*big.Int, sid, tau *big.Int, round, index uint64) error {
	if ch == nil || ro == nil || !reflect.DeepEqual(ch.Config, expectedCH) || !reflect.DeepEqual(ro.Config, expectedRO) {
		return fmt.Errorf("request configuration differs")
	}
	if err := expectedRO.Validate(); err != nil {
		return err
	}
	if len(ro.Digests) != len(expectedRO.Objects) {
		return fmt.Errorf("digest list shape differs")
	}
	// Only the packed vector enters the verifier. Never trust the prover's
	// convenience fields as an independent source of public request parameters.
	decoded, err := DecodeCHPublic(expectedCH, CHPublicVector(ch))
	if err != nil {
		return err
	}
	ch = decoded
	if len(parameters.Additional) != len(expectedCH.Additional) {
		return fmt.Errorf("additional request parameters differ")
	}
	for i, extra := range ch.Extra {
		p, e := extraParameters(parameters, i)
		if e != nil {
			return e
		}
		if e = CheckRequest(extra, ro, slot, additionalConfig(expectedCH, expectedCH.Additional[i]), p, expectedRO, roots, sid, tau, round, index); e != nil {
			return e
		}
	}
	if err := checkDecodedLink(ch, ro, slot, sid, tau, round, index); err != nil {
		return err
	}
	if len(roots) != expectedRO.Roots || len(ro.Roots) != len(roots) {
		return fmt.Errorf("root list shape differs")
	}
	for j := range roots {
		if err := compareVariables(ro.Roots[j], roots[j]); err != nil {
			return fmt.Errorf("endorsed root list differs: %w", err)
		}
	}
	expected, err := NewCH(expectedCH)
	if err != nil {
		return err
	}
	if err = assignParameters(expected, parameters); err != nil {
		return err
	}
	for _, pair := range [][2][]frontend.Variable{{ch.Min, expected.Min}, {ch.Max, expected.Max}, {ch.Pattern, expected.Pattern}, {ch.Quantum, expected.Quantum}, {ch.MaskPositions, expected.MaskPositions}, {ch.MaskByte, expected.MaskByte}} {
		if err = compareVector(pair[0], pair[1]); err != nil {
			return fmt.Errorf("request rule differs: %w", err)
		}
	}
	if len(ch.Candidates) != len(expected.Candidates) {
		return fmt.Errorf("candidate shape differs")
	}
	for j := range ch.Candidates {
		if err = compareVector(ch.Candidates[j], expected.Candidates[j]); err != nil {
			return err
		}
	}
	_, err = canonicalVariable(ch.Commitment)
	return err
}
