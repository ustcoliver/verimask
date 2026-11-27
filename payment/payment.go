// Package payment implements full-width SHA-256 and Keccak-256 payment chains.
package payment

import (
	"crypto/rand"
	"crypto/sha256"
	"fmt"

	"golang.org/x/crypto/sha3"
)

type Algorithm string

const (
	SHA256           Algorithm = "sha256"
	Keccak256        Algorithm = "keccak256"
	DefaultAlgorithm           = Keccak256
	MaxRounds                  = 1024
)

// Token preserves all 256 bits, including values outside the BN254 scalar field.
type Token [32]byte

func (a Algorithm) Validate() error {
	if a != SHA256 && a != Keccak256 {
		return fmt.Errorf("unsupported payment algorithm %q", a)
	}
	return nil
}

// Profile identifies the algorithm and encoding for trusted key selection.
// The protocol must authenticate this profile; the string alone is not trust.
func (a Algorithm) Profile() (string, error) {
	if err := a.Validate(); err != nil {
		return "", err
	}
	return fmt.Sprintf("payment-%s-v3; tag564d000c; BE32; high128,low128; commitment SHA256", a), nil
}

// Hash evaluates H(0x564d000c || token), without field reduction.
func Hash(a Algorithm, token Token) (Token, error) {
	if err := a.Validate(); err != nil {
		return Token{}, err
	}
	var input [36]byte
	copy(input[:4], []byte{0x56, 0x4d, 0x00, 0x0c})
	copy(input[4:], token[:])
	if a == SHA256 {
		return Token(sha256.Sum256(input[:])), nil
	}
	h := sha3.NewLegacyKeccak256()
	_, _ = h.Write(input[:])
	var out Token
	copy(out[:], h.Sum(nil))
	return out, nil
}

// Chain keeps the seed and intermediate tokens private to the payment sender.
type Chain struct {
	algorithm Algorithm
	values    []Token
}

func NewChain(a Algorithm, rounds int) (*Chain, error) {
	if err := a.Validate(); err != nil {
		return nil, err
	}
	if rounds < 1 || rounds > MaxRounds {
		return nil, fmt.Errorf("payment rounds must be in 1..%d", MaxRounds)
	}
	values := make([]Token, rounds+1)
	if _, err := rand.Read(values[0][:]); err != nil {
		return nil, err
	}
	for i := 1; i <= rounds; i++ {
		var err error
		values[i], err = Hash(a, values[i-1])
		if err != nil {
			return nil, err
		}
	}
	return &Chain{algorithm: a, values: values}, nil
}

func (c *Chain) Algorithm() Algorithm { return c.algorithm }
func (c *Chain) Anchor() Token        { return c.values[len(c.values)-1] }

// Token returns the credential released after the specified delivery round.
// Round zero is the public anchor and is not a payment credential.
func (c *Chain) Token(round int) (Token, error) {
	if round < 1 || round >= len(c.values) {
		return Token{}, fmt.Errorf("payment round outside chain")
	}
	return c.values[len(c.values)-1-round], nil
}

// Verify checks the chain relation only. Session, signatures and monotonic
// payment progress must be checked by the protocol before accepting a token.
func Verify(a Algorithm, anchor, token Token, round int) error {
	if err := a.Validate(); err != nil {
		return err
	}
	if round < 1 || round > MaxRounds {
		return fmt.Errorf("payment round must be in 1..%d", MaxRounds)
	}
	for i := 0; i < round; i++ {
		var err error
		token, err = Hash(a, token)
		if err != nil {
			return err
		}
	}
	if token != anchor {
		return fmt.Errorf("payment anchor differs")
	}
	return nil
}
