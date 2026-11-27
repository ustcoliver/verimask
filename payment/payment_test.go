package payment

import (
	"crypto/sha256"
	"encoding/hex"
	"testing"
)

func TestFullWidthHashAndAlgorithmSelection(t *testing.T) {
	var token Token
	for i := range token {
		token[i] = 0xff
	}
	input := append([]byte{0x56, 0x4d, 0, 0x0c}, token[:]...)
	want := sha256.Sum256(input)
	got, err := Hash(SHA256, token)
	if err != nil || got != Token(want) {
		t.Fatal("SHA-256 domain or full-width input differs")
	}
	keccak, err := Hash(Keccak256, token)
	if err != nil || got == keccak {
		t.Fatal("algorithm selection failed")
	}
	// Independent Ethereum Keccak vector for the fixed prefix and all-ones input.
	if hex.EncodeToString(keccak[:]) != "73b45b965c15403b7b782e6b0bf37985c848d5beeb60ae940e1f4648a46a4554" {
		t.Fatal("Ethereum Keccak-256 vector differs")
	}
	for _, a := range []Algorithm{"", "sha3-256", "poseidon2", "SHA256"} {
		if _, err := Hash(a, token); err == nil {
			t.Fatalf("unknown algorithm %q accepted", a)
		}
	}
	shaProfile, _ := SHA256.Profile()
	keccakProfile, _ := Keccak256.Profile()
	if shaProfile == keccakProfile {
		t.Fatal("algorithm profiles collide")
	}
}

func TestChainsAndRejections(t *testing.T) {
	for _, a := range []Algorithm{SHA256, Keccak256} {
		for _, rounds := range []int{1, 20, 100, MaxRounds} {
			chain, err := NewChain(a, rounds)
			if err != nil {
				t.Fatal(err)
			}
			for _, round := range []int{1, rounds} {
				token, err := chain.Token(round)
				if err != nil {
					t.Fatal(err)
				}
				if err := Verify(a, chain.Anchor(), token, round); err != nil {
					t.Fatal(err)
				}
				other := SHA256
				if a == SHA256 {
					other = Keccak256
				}
				if Verify(other, chain.Anchor(), token, round) == nil {
					t.Fatal("wrong algorithm accepted")
				}
				token[0] ^= 1
				if Verify(a, chain.Anchor(), token, round) == nil {
					t.Fatal("wrong token accepted")
				}
			}
			for _, round := range []int{-1, 0, rounds + 1} {
				if _, err := chain.Token(round); err == nil {
					t.Fatal("invalid release round accepted")
				}
			}
		}
		for _, rounds := range []int{-1, 0, MaxRounds + 1} {
			if _, err := NewChain(a, rounds); err == nil {
				t.Fatal("invalid chain length accepted")
			}
			if Verify(a, Token{}, Token{}, rounds) == nil {
				t.Fatal("invalid verification round accepted")
			}
		}
	}
}
