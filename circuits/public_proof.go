package verimask

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"io"
	"math/big"
	"os"
	"path/filepath"

	"github.com/ustcoliver/verimask/payment"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/backend/groth16"
	"github.com/consensys/gnark/backend/plonk"
	"github.com/consensys/gnark/backend/witness"
	"github.com/consensys/gnark/frontend"
)

func artifactBytes(b []byte) Artifact {
	h := sha256.Sum256(b)
	return Artifact{Bytes: int64(len(b)), SHA256: hex.EncodeToString(h[:])}
}

// VerifierReference belongs to the buyer's trusted configuration. A hash sent
// alongside an untrusted proof or key does not establish trust in that key.
type VerifierReference struct {
	Backend    string   `json:"backend"`
	Descriptor string   `json:"descriptor"`
	Key        Artifact `json:"key"`
}

// PublicVerifier holds neither a constraint system nor a proving key.
type PublicVerifier struct {
	suite      *Suite
	descriptor string
	count      int
}

func publicCount(shape frontend.Circuit) (int, error) {
	switch c := shape.(type) {
	case *CHCircuit:
		x, err := NewCH(c.Config)
		if err != nil {
			return 0, err
		}
		n := len(x.PackedPublic)
		for _, extra := range x.Extra {
			n += len(extra.PackedPublic)
		}
		return n, nil
	case *ROCircuit:
		if err := c.Config.Validate(); err != nil {
			return 0, err
		}
		return 1 + len(c.Config.Objects) + c.Config.Roots, nil
	case *payment.Circuit:
		if err := c.Algorithm.Validate(); err != nil {
			return 0, err
		}
		return 2, nil
	default:
		return 0, fmt.Errorf("unsupported public circuit")
	}
}

// SaveVerifier exports only vk.bin. The reference must reach the buyer through
// its trusted request configuration, not through the seller's proposal.
func (s *Suite) SaveVerifier(directory string, shape frontend.Circuit) (VerifierReference, error) {
	d, err := descriptor(shape)
	if err != nil || d != s.Descriptor {
		return VerifierReference{}, fmt.Errorf("verifier configuration mismatch")
	}
	if err = os.Mkdir(directory, 0700); err != nil {
		return VerifierReference{}, err
	}
	var key io.WriterTo
	switch s.Backend {
	case "groth16":
		key = s.GVK
	case "plonk":
		key = s.PVK
	default:
		return VerifierReference{}, fmt.Errorf("unknown backend")
	}
	path := filepath.Join(directory, "vk.bin")
	if err = writeBinary(path, key); err != nil {
		return VerifierReference{}, err
	}
	a, err := fileArtifact(path)
	return VerifierReference{Backend: s.Backend, Descriptor: d, Key: a}, err
}

func checkedFile(path string, expected Artifact, limit int64) ([]byte, error) {
	if expected.Bytes <= 0 || expected.Bytes > limit {
		return nil, fmt.Errorf("invalid artifact size")
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() != expected.Bytes {
		return nil, fmt.Errorf("artifact size mismatch")
	}
	b, err := io.ReadAll(io.LimitReader(f, expected.Bytes+1))
	if err != nil {
		return nil, err
	}
	if artifactBytes(b) != expected {
		return nil, fmt.Errorf("artifact digest mismatch")
	}
	return b, nil
}

func decodeBinary(raw []byte, target io.ReaderFrom) error {
	n, err := target.ReadFrom(bytes.NewReader(raw))
	if err != nil {
		return err
	}
	if n != int64(len(raw)) {
		return fmt.Errorf("unconsumed artifact bytes")
	}
	return nil
}

func LoadPublicVerifier(directory string, shape frontend.Circuit, trusted VerifierReference) (*PublicVerifier, error) {
	d, err := descriptor(shape)
	if err != nil || d != trusted.Descriptor {
		return nil, fmt.Errorf("trusted key/circuit configuration mismatch")
	}
	count, err := publicCount(shape)
	if err != nil {
		return nil, err
	}
	raw, err := checkedFile(filepath.Join(directory, "vk.bin"), trusted.Key, 16<<20)
	if err != nil {
		return nil, err
	}
	s := &Suite{Backend: trusted.Backend, Descriptor: d, hashProfile: circuitHashProfile(shape), paymentCommitment: isPaymentCircuit(shape)}
	var key io.ReaderFrom
	switch trusted.Backend {
	case "groth16":
		s.GVK = groth16.NewVerifyingKey(ecc.BN254)
		key = s.GVK
	case "plonk":
		s.PVK = plonk.NewVerifyingKey(ecc.BN254)
		key = s.PVK
	default:
		return nil, fmt.Errorf("unknown backend")
	}
	if err = decodeBinary(raw, key); err != nil {
		return nil, err
	}
	return &PublicVerifier{suite: s, descriptor: d, count: count}, nil
}

// Check the serialized witness BEFORE decoding: reject secret elements,
// unexpected lengths and integers that would otherwise reduce modulo Fr.
func checkPublicEncoding(raw []byte, count int) error {
	if count < 1 || len(raw) != 12+32*count {
		return fmt.Errorf("public witness length mismatch")
	}
	if binary.BigEndian.Uint32(raw[:4]) != uint32(count) || binary.BigEndian.Uint32(raw[4:8]) != 0 || binary.BigEndian.Uint32(raw[8:12]) != uint32(count) {
		return fmt.Errorf("public witness contains secrets or wrong counts")
	}
	for i := 0; i < count; i++ {
		if new(big.Int).SetBytes(raw[12+32*i:12+32*(i+1)]).Cmp(fr.Modulus()) >= 0 {
			return fmt.Errorf("noncanonical public element")
		}
	}
	return nil
}

// SavePublic is the seller-to-buyer export. Full remains seller-side only.
func (p *Proof) SavePublic(directory string) (map[string]Artifact, error) {
	if p == nil || p.Public == nil {
		return nil, fmt.Errorf("missing proof public witness")
	}
	raw, err := p.Public.MarshalBinary()
	if err != nil {
		return nil, err
	}
	if err = checkPublicEncoding(raw, len(p.Inputs())); err != nil {
		return nil, err
	}
	var proof io.WriterTo
	switch p.Backend {
	case "groth16":
		proof = p.G
	case "plonk":
		proof = p.P
	default:
		return nil, fmt.Errorf("unknown backend")
	}
	if proof == nil {
		return nil, fmt.Errorf("missing proof")
	}
	if err = os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	if err = writeBinary(filepath.Join(directory, "proof.bin"), proof); err != nil {
		return nil, err
	}
	if err = os.WriteFile(filepath.Join(directory, "public.bin"), raw, 0600); err != nil {
		return nil, err
	}
	files := map[string]Artifact{}
	for _, name := range []string{"proof.bin", "public.bin"} {
		a, e := fileArtifact(filepath.Join(directory, name))
		if e != nil {
			return nil, e
		}
		files[name] = a
	}
	return files, nil
}

// LoadProof accepts exactly the two public files, checks their bytes, then
// verifies the proof with the same public witness used by request checking.
func (v *PublicVerifier) LoadProof(directory string, files map[string]Artifact) (*Proof, error) {
	if v == nil || v.suite == nil || len(files) != 2 {
		return nil, fmt.Errorf("invalid public proof files")
	}
	entries, err := os.ReadDir(directory)
	if err != nil {
		return nil, err
	}
	if len(entries) != 2 {
		return nil, fmt.Errorf("public proof directory must contain only proof.bin and public.bin")
	}
	for _, e := range entries {
		if e.IsDir() || (e.Name() != "proof.bin" && e.Name() != "public.bin") {
			return nil, fmt.Errorf("unexpected public proof file")
		}
	}
	raw, err := checkedFile(filepath.Join(directory, "public.bin"), files["public.bin"], int64(12+32*v.count))
	if err != nil {
		return nil, err
	}
	if err = checkPublicEncoding(raw, v.count); err != nil {
		return nil, err
	}
	p := &Proof{Backend: v.suite.Backend}
	p.Public, err = witness.New(ecc.BN254.ScalarField())
	if err != nil {
		return nil, err
	}
	if err = decodeBinary(raw, p.Public); err != nil {
		return nil, err
	}
	raw, err = checkedFile(filepath.Join(directory, "proof.bin"), files["proof.bin"], 1<<20)
	if err != nil {
		return nil, err
	}
	var proof io.ReaderFrom
	if p.Backend == "groth16" {
		p.G = groth16.NewProof(ecc.BN254)
		proof = p.G
	} else {
		p.P = plonk.NewProof(ecc.BN254)
		proof = p.P
	}
	if err = decodeBinary(raw, proof); err != nil {
		return nil, err
	}
	if err = v.suite.Verify(p, p.Public); err != nil {
		return nil, err
	}
	return p, nil
}
