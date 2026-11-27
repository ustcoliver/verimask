package verimask

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/ustcoliver/verimask/payment"

	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
)

func TestPaymentProofProfilesAndPublicVerification(t *testing.T) {
	type result struct {
		suite *Suite
		proof *Proof
	}
	byBackend := map[string][]result{}
	for _, algorithm := range []payment.Algorithm{payment.SHA256, payment.Keccak256} {
		for _, backend := range []string{"groth16", "plonk"} {
			t.Run(string(algorithm)+"/"+backend, func(t *testing.T) {
				shape := &payment.Circuit{Algorithm: algorithm}
				suite, err := TestSetup(backend, shape)
				if err != nil {
					t.Fatal(err)
				}
				root := t.TempDir()
				keyDir := filepath.Join(root, "private-keys")
				metadata, err := suite.Save(keyDir)
				if err != nil {
					t.Fatal(err)
				}
				profile, _ := algorithm.Profile()
				if metadata.HashProfile != profile || metadata.CircuitVersion != 3 {
					t.Fatal("payment profile not preserved")
				}
				suite, err = LoadSuite(keyDir, shape)
				if err != nil {
					t.Fatal(err)
				}
				other := payment.SHA256
				if algorithm == payment.SHA256 {
					other = payment.Keccak256
				}
				if _, err := LoadSuite(keyDir, &payment.Circuit{Algorithm: other}); err == nil {
					t.Fatal("wrong algorithm key loaded")
				}
				var token payment.Token
				for i := range token {
					token[i] = 0xff
				}
				anchor, err := payment.Hash(algorithm, token)
				if err != nil {
					t.Fatal(err)
				}
				assignment, _ := payment.Assignment(algorithm, anchor, token)
				proof, err := suite.Prove(assignment)
				if err != nil {
					t.Fatal(err)
				}
				if err := payment.CheckPublicInputs(proof.Inputs(), anchor); err != nil {
					t.Fatal(err)
				}
				byBackend[backend] = append(byBackend[backend], result{suite, proof})
				privateDir := filepath.Join(root, "private-proof")
				privateFiles, err := proof.Save(privateDir)
				if err != nil {
					t.Fatal(err)
				}
				if _, err = suite.LoadProof(privateDir, privateFiles); err != nil {
					t.Fatal(err)
				}
				verifierDir := filepath.Join(root, "verifier")
				trusted, err := suite.SaveVerifier(verifierDir, shape)
				if err != nil {
					t.Fatal(err)
				}
				if _, err = LoadPublicVerifier(verifierDir, &payment.Circuit{Algorithm: other}, trusted); err == nil {
					t.Fatal("wrong trusted algorithm accepted")
				}
				buyer, err := LoadPublicVerifier(verifierDir, shape, trusted)
				if err != nil {
					t.Fatal(err)
				}
				publicDir := filepath.Join(root, "public-proof")
				files, err := proof.SavePublic(publicDir)
				if err != nil {
					t.Fatal(err)
				}
				read, err := buyer.LoadProof(publicDir, files)
				if err != nil {
					t.Fatal(err)
				}
				if read.Full != nil {
					t.Fatal("buyer loaded a secret witness")
				}
				if err := payment.CheckPublicInputs(read.Inputs(), anchor); err != nil {
					t.Fatal(err)
				}
				if _, err = proof.SolidityProof(); err != nil {
					t.Fatal(err)
				}
				fullPath := filepath.Join(root, "Verifier.sol")
				if err = suite.ExportSolidity(fullPath); err != nil {
					t.Fatal(err)
				}
				compactPath := filepath.Join(root, "PaymentVerifier.sol")
				if backend == "groth16" {
					if err := suite.ExportPaymentVerifier(compactPath); err != nil {
						t.Fatal(err)
					}
					full, err := os.ReadFile(fullPath)
					if err != nil {
						t.Fatal(err)
					}
					compact, err := os.ReadFile(compactPath)
					if err != nil {
						t.Fatal(err)
					}
					proofEntry := []byte("function verifyProof(")
					fullIndex, compactIndex := bytes.Index(full, proofEntry), bytes.Index(compact, proofEntry)
					if fullIndex < 0 || compactIndex < 0 || !bytes.Equal(full[fullIndex:], compact[compactIndex:]) {
						t.Fatal("uncompressed verifier entry point changed")
					}
					for _, entry := range []string{"function compressProof(", "function verifyCompressedProof("} {
						if !bytes.Contains(full, []byte(entry)) || bytes.Contains(compact, []byte(entry)) {
							t.Fatalf("unexpected availability of %s", entry)
						}
					}
				} else if err := suite.ExportPaymentVerifier(compactPath); err == nil {
					t.Fatal("PLONK accepted by Groth16 payment verifier export")
				}
				// The descriptor must reject another algorithm before proving.
				wrongAssignment, _ := payment.Assignment(other, anchor, token)
				if _, err = suite.Prove(wrongAssignment); err == nil {
					t.Fatal("wrong algorithm assignment proved")
				}
				// A matching descriptor cannot make a false preimage relation valid.
				wrongAnchor := anchor
				wrongAnchor[0] ^= 1
				invalid, _ := payment.Assignment(algorithm, wrongAnchor, token)
				if _, err = suite.Prove(invalid); err == nil {
					t.Fatal("false payment relation proved")
				}
				vector := read.Public.Vector().(fr.Vector)
				vector[0].Add(&vector[0], new(fr.Element).SetOne())
				if suite.Verify(read, read.Public) == nil {
					t.Fatal("changed payment public input accepted")
				}
				// A claimed hash profile cannot switch algorithms on existing keys.
				path := filepath.Join(keyDir, "metadata.json")
				metadata.HashProfile, _ = other.Profile()
				raw, _ := json.Marshal(metadata)
				if err = os.WriteFile(path, raw, 0600); err != nil {
					t.Fatal(err)
				}
				if _, err = LoadSuite(keyDir, shape); err == nil {
					t.Fatal("changed payment hash metadata loaded")
				}
			})
		}
	}
	for backend, results := range byBackend {
		if len(results) != 2 {
			t.Fatalf("incomplete payment coverage for %s", backend)
		}
		if results[1].suite.Verify(results[0].proof, results[0].proof.Public) == nil ||
			results[0].suite.Verify(results[1].proof, results[1].proof.Public) == nil {
			t.Fatalf("%s accepts another algorithm's proof", backend)
		}
	}
}
