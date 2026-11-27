package verimask

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/backend/plonk"
	"github.com/consensys/gnark/test/unsafekzg"
)

func TestProofArtifactsAndRejections(t *testing.T) {
	config := CHConfig{Schema: 1, Object: Object{Kind: Field, ID: 1, Type: Number}, Constraint: Range, Mask: Precision}
	parameters := CHParameters{Min: Numeric(-30), Max: Numeric(30), Quantum: 5}
	shape, err := NewCH(config)
	if err != nil {
		t.Fatal(err)
	}
	for _, backend := range []string{"groth16", "plonk"} {
		t.Run(backend, func(t *testing.T) {
			s, err := TestSetup(backend, shape)
			if err != nil {
				t.Fatal(err)
			}
			root := t.TempDir()
			keys := filepath.Join(root, "keys")
			if _, err = s.Save(keys); err != nil {
				t.Fatal(err)
			}
			s, err = LoadSuite(keys, shape)
			if err != nil {
				t.Fatal(err)
			}
			metadataPath := filepath.Join(keys, "metadata.json")
			metadataRaw, err := os.ReadFile(metadataPath)
			if err != nil {
				t.Fatal(err)
			}
			for _, kind := range []string{"circuit", "encoding", "hash", "descriptor"} {
				var m SuiteMetadata
				if err := json.Unmarshal(metadataRaw, &m); err != nil {
					t.Fatal(err)
				}
				switch kind {
				case "circuit":
					m.CircuitVersion--
				case "encoding":
					m.EncodingVersion--
				case "hash":
					m.HashProfile = "legacy-MiMC"
				case "descriptor":
					m.Descriptor = "legacy-unversioned-config"
				}
				bad, err := json.Marshal(m)
				if err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile(metadataPath, bad, 0600); err != nil {
					t.Fatal(err)
				}
				if _, err := LoadSuite(keys, shape); err == nil {
					t.Fatalf("wrong %s profile loaded", kind)
				}
			}
			if err := os.WriteFile(metadataPath, metadataRaw, 0600); err != nil {
				t.Fatal(err)
			}
			assignment, _, err := AssignCH(config, parameters, testInput(Numeric(-18)))
			if err != nil {
				t.Fatal(err)
			}
			p, err := s.Prove(assignment)
			if err != nil {
				t.Fatal(err)
			}
			proofs := filepath.Join(root, "proofs")
			files, err := p.Save(proofs)
			if err != nil {
				t.Fatal(err)
			}
			p, err = s.LoadProof(proofs, files)
			if err != nil {
				t.Fatal(err)
			}
			other, err := TestSetup(backend, shape)
			if err != nil {
				t.Fatal(err)
			}
			if backend == "plonk" {
				// NewSRS caches a test SRS by curve and size in this process;
				// repeat Setup of the same circuit is therefore the same key.
				// Request a distinct test SRS for the wrong-key rejection check.
				srs, lag, e := unsafekzg.NewSRS(other.CS, unsafekzg.WithToxicSeed([]byte("different test SRS")))
				if e != nil {
					t.Fatal(e)
				}
				other.PPK, other.PVK, e = plonk.Setup(other.CS, srs, lag)
				if e != nil {
					t.Fatal(e)
				}
			}
			if other.Verify(p, p.Public) == nil {
				t.Fatal("different Setup key accepts proof")
			}
			v := p.Public.Vector().(fr.Vector)
			v[0].Add(&v[0], new(fr.Element).SetOne())
			if s.Verify(p, p.Public) == nil {
				t.Fatal("changed public input accepted")
			}
			invalid := *assignment
			invalid.Digest = Int(0)
			if _, err = s.Prove(&invalid); err == nil {
				t.Fatal("invalid data relation proved")
			}
			cfg := CHConfig{Schema: 2, Object: Object{Kind: Field, ID: 1, Type: Number}}
			differentShape, _ := NewCH(cfg)
			if _, err = LoadSuite(keys, differentShape); err == nil {
				t.Fatal("different circuit configuration loaded")
			}
			// Failure must occur before decoding or proof verification.
			path := filepath.Join(proofs, "proof.bin")
			original, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if err = os.WriteFile(path, append(original, 0), 0600); err != nil {
				t.Fatal(err)
			}
			if _, err = s.LoadProof(proofs, files); err == nil {
				t.Fatal("modified proof artifact accepted")
			}
			path = filepath.Join(keys, "vk.bin")
			original, err = os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if err = os.WriteFile(path, append(original, 0), 0600); err != nil {
				t.Fatal(err)
			}
			if _, err = LoadSuite(keys, shape); err == nil {
				t.Fatal("modified key artifact accepted")
			}
		})
	}
}
