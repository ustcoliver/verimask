package verimask

import (
	"crypto/rand"
	"fmt"
	"math/big"

	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/std/math/cmp"
)

type Kind uint8

const (
	Field     Kind = 1
	Attribute Kind = 2
)

type DataType uint8

const (
	Number DataType = 1
	Bytes  DataType = 2
)

// Numbers are signed int64 values (fixed-point scale is part of the schema).
// Strings are exact byte strings, not integers reduced modulo the scalar field.
type Object struct {
	Kind     Kind     `json:"kind"`
	ID       uint64   `json:"id"`
	Position int      `json:"position"`
	Type     DataType `json:"type"`
	MaxBytes int      `json:"max_bytes,omitempty"`
}

func (o Object) Validate() error {
	if o.Kind != Field && o.Kind != Attribute {
		return fmt.Errorf("unknown object kind")
	}
	if o.Position < 0 || o.Position > 1<<20 {
		return fmt.Errorf("invalid object position")
	}
	if o.Type == Number {
		if o.MaxBytes != 0 {
			return fmt.Errorf("numeric object has byte capacity")
		}
		return nil
	}
	if o.Type != Bytes || o.MaxBytes < 1 || o.MaxBytes > 64 {
		return fmt.Errorf("byte capacity must be 1..64")
	}
	return nil
}

type Value struct {
	Number int64
	Bytes  []byte
}

func Numeric(n int64) Value { return Value{Number: n} }
func Text(s string) Value   { return Value{Bytes: []byte(s)} }

// Circuit payload: numeric [magnitude, negative]; bytes [length, bytes...].
// All padding is zero and constrained, including zero's sign.
func (o Object) Width() int {
	if o.Type == Number {
		return 2
	}
	return 1 + o.MaxBytes
}
func (o Object) Assignment(v Value) ([]frontend.Variable, error) {
	if err := o.Validate(); err != nil {
		return nil, err
	}
	out := make([]frontend.Variable, o.Width())
	for j := range out {
		out[j] = 0
	}
	if o.Type == Number {
		if len(v.Bytes) != 0 {
			return nil, fmt.Errorf("bytes supplied for numeric object")
		}
		n := big.NewInt(v.Number)
		if n.Sign() < 0 {
			out[1] = 1
			n.Abs(n)
		}
		out[0] = n
	} else {
		if v.Number != 0 || len(v.Bytes) > o.MaxBytes {
			return nil, fmt.Errorf("invalid byte value")
		}
		out[0] = len(v.Bytes)
		for j, b := range v.Bytes {
			out[1+j] = b
		}
	}
	return out, nil
}

func comparator(api frontend.API, bits int) *cmp.BoundedComparator {
	return cmp.NewBoundedComparator(api, new(big.Int).Sub(new(big.Int).Lsh(big.NewInt(1), uint(bits)), big.NewInt(1)), false)
}

func constrainValue(api frontend.API, o Object, v []frontend.Variable) []frontend.Variable {
	if len(v) != o.Width() {
		panic("value width mismatch")
	}
	if o.Type == Number {
		// Biased signed encoding gives the int64 bounds and a unique sign:
		// positive magnitudes are <2^63; negative ones are 1..2^63.
		bias := new(big.Int).Lsh(big.NewInt(1), 63)
		bits := api.ToBinary(api.Add(bias, numericScalar(api, v)), 64)
		api.AssertIsEqual(v[1], api.Sub(1, bits[63]))
		return nil
	}
	// Boolean, monotone flags with this sum uniquely encode the active prefix.
	// The hint only supplies a witness; these equations enforce its correctness.
	flags, e := api.Compiler().NewHint(activeHint, o.MaxBytes, v[0])
	if e != nil {
		panic(e)
	}
	sum := frontend.Variable(0)
	for j, a := range flags {
		api.AssertIsBoolean(a)
		sum = api.Add(sum, a)
		if j > 0 {
			api.AssertIsEqual(api.Mul(a, api.Sub(1, flags[j-1])), 0)
		}
		api.ToBinary(v[j+1], 8)
		api.AssertIsEqual(api.Mul(api.Sub(1, a), v[j+1]), 0)
	}
	api.AssertIsEqual(sum, v[0])
	return flags
}

func numericScalar(api frontend.API, v []frontend.Variable) frontend.Variable {
	return api.Mul(api.Sub(1, api.Mul(2, v[1])), v[0])
}

func LeafHash(schema, did, rid uint64, o Object, v Value, salt *big.Int) (*big.Int, error) {
	return compactLeafNative(schema, did, rid, o, v, salt)
}

func RandomBlind() (*big.Int, error) {
	return rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
}
