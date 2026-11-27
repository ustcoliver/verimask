package verimask

import (
	"math/big"
	"path/filepath"
	"testing"
)

func TestCHProofPublicAcceptance(t *testing.T) {
	schema, data, cfg, params, roCfg := SmokeFixture()
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	roots := []*big.Int{batch.Root, Int(8), Int(9)}
	sid, tau := Int(123), Int(456)
	ro, err := AssignRO(roCfg, batch, 0, 0, tau, roots, 0)
	if err != nil {
		t.Fatal(err)
	}
	leaf, err := batch.Leaf(0, 0, cfg[0].Object)
	if err != nil {
		t.Fatal(err)
	}
	in, err := BatchCHInput(leaf, sid, tau, 1, 0)
	if err != nil {
		t.Fatal(err)
	}
	for _, backend := range []string{"groth16", "plonk"} {
		t.Run(backend, func(t *testing.T) {
			shape, _ := NewCH(cfg[0])
			suite, err := TestSetup(backend, shape)
			if err != nil {
				t.Fatal(err)
			}
			for _, different := range []bool{false, true} {
				p := params[0]
				if different {
					p.Min = Numeric(-31)
				}
				ch, _, err := AssignCH(cfg[0], p, in)
				if err != nil {
					t.Fatal(err)
				}
				proof, err := suite.Prove(ch)
				if err != nil {
					t.Fatal(err)
				}
				public, err := proof.CHPublic(cfg[0])
				if err != nil {
					t.Fatal(err)
				}
				err = CheckRequest(public, ro, 0, cfg[0], params[0], roCfg, roots, sid, tau, 1, 0)
				if different && err == nil {
					t.Fatal("valid proof for another request accepted")
				}
				if !different && err != nil {
					t.Fatal(err)
				}
			}
		})
	}
}

func TestROProofPublicAcceptance(t *testing.T) {
	schema, data, _, _, config := SmokeFixture()
	batch, err := BuildBatch(schema, data)
	if err != nil {
		t.Fatal(err)
	}
	roots := []*big.Int{batch.Root, Int(8), Int(9)}
	assignment, err := AssignRO(config, batch, 0, 0, Int(456), roots, 0)
	if err != nil {
		t.Fatal(err)
	}
	for _, backend := range []string{"groth16", "plonk"} {
		t.Run(backend, func(t *testing.T) {
			shape, err := NewRO(config)
			if err != nil {
				t.Fatal(err)
			}
			suite, err := TestSetup(backend, shape)
			if err != nil {
				t.Fatal(err)
			}
			proof, err := suite.Prove(assignment)
			if err != nil {
				t.Fatal(err)
			}
			root := t.TempDir()
			keyDir := filepath.Join(root, "verifier")
			trusted, err := suite.SaveVerifier(keyDir, shape)
			if err != nil {
				t.Fatal(err)
			}
			buyer, err := LoadPublicVerifier(keyDir, shape, trusted)
			if err != nil {
				t.Fatal(err)
			}
			proofDir := filepath.Join(root, "public")
			files, err := proof.SavePublic(proofDir)
			if err != nil {
				t.Fatal(err)
			}
			read, err := buyer.LoadProof(proofDir, files)
			if err != nil {
				t.Fatal(err)
			}
			inputs := read.Inputs()
			if read.Full != nil || len(inputs) != 1+len(config.Objects)+len(roots) || inputs[0].Cmp(Int(456)) != 0 {
				t.Fatal("RO public witness differs")
			}
			for i, expected := range roots {
				if inputs[1+len(config.Objects)+i].Cmp(expected) != 0 {
					t.Fatal("endorsed root list differs")
				}
			}
		})
	}
}
