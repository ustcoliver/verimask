package verimask

import (
	"encoding/binary"
	"math"
	"os"
	"path/filepath"
	"testing"

	"github.com/ustcoliver/verimask/payment"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/frontend"
)

func TestPublicEncodingRejectsSecretsAndReduction(t *testing.T) {
	shape := &payment.Circuit{Algorithm: payment.Keccak256, Anchor: [2]frontend.Variable{Int(1), Int(2)}}
	w, err := frontend.NewWitness(shape, ecc.BN254.ScalarField(), frontend.PublicOnly())
	if err != nil {
		t.Fatal(err)
	}
	raw, err := w.MarshalBinary()
	if err != nil {
		t.Fatal(err)
	}
	if err = checkPublicEncoding(raw, 2); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"secret", "count", "modulus", "trailing", "short", "zero"} {
		t.Run(name, func(t *testing.T) {
			bad := append([]byte{}, raw...)
			switch name {
			case "secret":
				binary.BigEndian.PutUint32(bad[4:8], 1)
			case "count":
				binary.BigEndian.PutUint32(bad[8:12], math.MaxUint32)
			case "modulus":
				fr.Modulus().FillBytes(bad[12:44])
			case "trailing":
				bad = append(bad, 0)
			case "short":
				bad = bad[:len(bad)-1]
			case "zero":
				bad = make([]byte, 12)
			}
			if checkPublicEncoding(bad, 2) == nil {
				t.Fatal("malformed public encoding accepted")
			}
		})
	}
}

func TestPublicProofFilesAreVerifiedAndPublicOnly(t *testing.T) {
	_, _, config, parameters, _ := SmokeFixture()
	shape, _ := NewCH(config[0])
	suite, err := TestSetup("groth16", shape)
	if err != nil {
		t.Fatal(err)
	}
	assignment, _, err := AssignCH(config[0], parameters[0], testInput(Numeric(-18)))
	if err != nil {
		t.Fatal(err)
	}
	proof, err := suite.Prove(assignment)
	if err != nil {
		t.Fatal(err)
	}
	root := t.TempDir()
	keyDir := filepath.Join(root, "verifier")
	publicDir := filepath.Join(root, "public")
	trusted, err := suite.SaveVerifier(keyDir, shape)
	if err != nil {
		t.Fatal(err)
	}
	verifier, err := LoadPublicVerifier(keyDir, shape, trusted)
	if err != nil {
		t.Fatal(err)
	}
	files, err := proof.SavePublic(publicDir)
	if err != nil {
		t.Fatal(err)
	}
	loaded, err := verifier.LoadProof(publicDir, files)
	if err != nil || loaded.Full != nil {
		t.Fatalf("public-only verification failed: %v", err)
	}
	if suite.Verify(nil, proof.Public) == nil || suite.Verify(proof, nil) == nil {
		t.Fatal("missing verification input accepted")
	}
	if err := os.WriteFile(filepath.Join(publicDir, "witness.bin"), []byte("private"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := verifier.LoadProof(publicDir, files); err == nil {
		t.Fatal("secret or extra file accepted")
	}
	if err := os.Remove(filepath.Join(publicDir, "witness.bin")); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(publicDir, "public.bin")
	original, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	changed := append([]byte{}, original...)
	changed[len(changed)-1] ^= 1
	if err := os.WriteFile(path, changed, 0600); err != nil {
		t.Fatal(err)
	}
	files["public.bin"] = artifactBytes(changed)
	if _, err := verifier.LoadProof(publicDir, files); err == nil {
		t.Fatal("self-reported checksum bypassed proof verification")
	}
	if err := os.WriteFile(path, original, 0600); err != nil {
		t.Fatal(err)
	}
	files["public.bin"] = artifactBytes(original)
	path = filepath.Join(publicDir, "proof.bin")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	raw = append(raw, 0)
	if err := os.WriteFile(path, raw, 0600); err != nil {
		t.Fatal(err)
	}
	files["proof.bin"] = artifactBytes(raw)
	if _, err := verifier.LoadProof(publicDir, files); err == nil {
		t.Fatal("trailing proof bytes accepted")
	}
	badReference := trusted
	badReference.Key.SHA256 = "wrong"
	if _, err := LoadPublicVerifier(keyDir, shape, badReference); err == nil {
		t.Fatal("untrusted key checksum accepted")
	}
}
