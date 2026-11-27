package verimask

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math/big"
	"os"
	"path/filepath"
	"reflect"
	"time"

	"github.com/ustcoliver/verimask/payment"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/backend"
	"github.com/consensys/gnark/backend/groth16"
	"github.com/consensys/gnark/backend/plonk"
	"github.com/consensys/gnark/backend/solidity"
	"github.com/consensys/gnark/backend/witness"
	"github.com/consensys/gnark/constraint"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/frontend/cs/r1cs"
	"github.com/consensys/gnark/frontend/cs/scs"
	"github.com/consensys/gnark/test/unsafekzg"
)

// Bump CircuitVersion when the implemented relation changes even if its JSON
// configuration and input sizes stay the same. EncodingVersion describes tuples.
const CircuitVersion = 2
const HashProfile = "BN254-Poseidon2-MD-t2-RF6-RP50-d5-IV0"

type Suite struct {
	hashProfile        string
	paymentCommitment  bool
	RelationVersion    int
	Backend            string
	CS                 constraint.ConstraintSystem
	GPK                groth16.ProvingKey
	GVK                groth16.VerifyingKey
	PPK                plonk.ProvingKey
	PVK                plonk.VerifyingKey
	Descriptor         string
	CompileNS, SetupNS int64
}
type SuiteMetadata struct {
	CircuitVersion  int                 `json:"circuit_version"`
	EncodingVersion uint64              `json:"encoding_version"`
	HashProfile     string              `json:"hash_profile"`
	Backend         string              `json:"backend"`
	Curve           string              `json:"curve"`
	Descriptor      string              `json:"descriptor"`
	SetupScope      string              `json:"setup_scope"`
	Constraints     int                 `json:"constraints"`
	CompileNS       int64               `json:"compile_ns"`
	SetupNS         int64               `json:"setup_ns"`
	Files           map[string]Artifact `json:"files"`
}

func descriptor(c frontend.Circuit) (string, error) {
	if c == nil || (reflect.ValueOf(c).Kind() == reflect.Ptr && reflect.ValueOf(c).IsNil()) {
		return "", fmt.Errorf("missing circuit")
	}
	var config any
	switch v := c.(type) {
	case *CHCircuit:
		config = v.Config
	case *ROCircuit:
		config = v.Config
	case *payment.Circuit:
		if err := v.Algorithm.Validate(); err != nil {
			return "", err
		}
		config = v.Algorithm
	default:
		return "", fmt.Errorf("unsupported revised circuit")
	}
	b, err := json.Marshal(struct {
		CircuitVersion  int    `json:"circuit_version"`
		EncodingVersion uint64 `json:"encoding_version"`
		HashProfile     string `json:"hash_profile"`
		Config          any    `json:"config"`
	}{relationVersion(c), EncodingVersion, circuitHashProfile(c), config})
	return reflect.TypeOf(c).String() + ":" + string(b), err
}

func relationVersion(c frontend.Circuit) int {
	if isPaymentCircuit(c) {
		return 3
	}
	if ch, ok := c.(*CHCircuit); ok && len(ch.Config.Additional) > 0 {
		return 3
	}
	return CircuitVersion
}

// TestSetup implements functional testing only. Neither local Groth16 Setup
// nor PLONK's unsafekzg fixture is a production multi-party ceremony.
func TestSetup(backend string, c frontend.Circuit) (*Suite, error) {
	d, err := descriptor(c)
	if err != nil {
		return nil, err
	}
	s := &Suite{Backend: backend, Descriptor: d, RelationVersion: relationVersion(c), hashProfile: circuitHashProfile(c), paymentCommitment: isPaymentCircuit(c)}
	start := time.Now()
	switch backend {
	case "groth16":
		s.CS, err = frontend.Compile(ecc.BN254.ScalarField(), r1cs.NewBuilder, c)
	case "plonk":
		s.CS, err = frontend.Compile(ecc.BN254.ScalarField(), scs.NewBuilder, c)
	default:
		return nil, fmt.Errorf("unknown backend")
	}
	s.CompileNS = time.Since(start).Nanoseconds()
	if err != nil {
		return nil, err
	}
	start = time.Now()
	if backend == "groth16" {
		s.GPK, s.GVK, err = groth16.Setup(s.CS)
	} else {
		sr, lag, e := unsafekzg.NewSRS(s.CS)
		if e != nil {
			return nil, e
		}
		s.PPK, s.PVK, err = plonk.Setup(s.CS, sr, lag)
	}
	s.SetupNS = time.Since(start).Nanoseconds()
	return s, err
}
func fileArtifact(path string) (Artifact, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return Artifact{}, err
	}
	hash := sha256.Sum256(b)
	return Artifact{Bytes: int64(len(b)), SHA256: hex.EncodeToString(hash[:])}, nil
}
func writeBinary(path string, value io.WriterTo) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	_, err = value.WriteTo(f)
	closeErr := f.Close()
	if err != nil {
		return err
	}
	return closeErr
}
func readBinary(path string, value io.ReaderFrom) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	n, err := value.ReadFrom(f)
	if err != nil {
		return err
	}
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if n != info.Size() {
		return fmt.Errorf("unconsumed artifact bytes")
	}
	return nil
}
func (s *Suite) Save(directory string) (*SuiteMetadata, error) {
	if err := os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	m := &SuiteMetadata{Backend: s.Backend, Curve: "BN254", Descriptor: s.Descriptor, SetupScope: "local test Setup; no ceremony", Constraints: s.CS.GetNbConstraints(), CompileNS: s.CompileNS, SetupNS: s.SetupNS, Files: map[string]Artifact{}}
	m.CircuitVersion, m.EncodingVersion, m.HashProfile = CircuitVersion, EncodingVersion, s.hashProfile
	if s.RelationVersion != 0 {
		m.CircuitVersion = s.RelationVersion
	}
	objects := map[string]io.WriterTo{"ccs.bin": s.CS}
	if s.Backend == "groth16" {
		objects["pk.bin"] = s.GPK
		objects["vk.bin"] = s.GVK
	} else {
		objects["pk.bin"] = s.PPK
		objects["vk.bin"] = s.PVK
	}
	for name, obj := range objects {
		path := filepath.Join(directory, name)
		if err := writeBinary(path, obj); err != nil {
			return nil, err
		}
		a, err := fileArtifact(path)
		if err != nil {
			return nil, err
		}
		m.Files[name] = a
	}
	b, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return nil, err
	}
	return m, os.WriteFile(filepath.Join(directory, "metadata.json"), append(b, '\n'), 0600)
}
func LoadSuite(directory string, c frontend.Circuit) (*Suite, error) {
	raw, err := os.ReadFile(filepath.Join(directory, "metadata.json"))
	if err != nil {
		return nil, err
	}
	var m SuiteMetadata
	if err = json.Unmarshal(raw, &m); err != nil {
		return nil, err
	}
	d, err := descriptor(c)
	if err != nil || d != m.Descriptor || m.Curve != "BN254" || m.CircuitVersion != relationVersion(c) || m.EncodingVersion != EncodingVersion || m.HashProfile != circuitHashProfile(c) {
		return nil, fmt.Errorf("artifact/circuit configuration mismatch")
	}
	for _, name := range []string{"ccs.bin", "pk.bin", "vk.bin"} {
		a, err := fileArtifact(filepath.Join(directory, name))
		if err != nil {
			return nil, err
		}
		if a != m.Files[name] {
			return nil, fmt.Errorf("%s digest mismatch", name)
		}
	}
	s := &Suite{Backend: m.Backend, Descriptor: d, RelationVersion: m.CircuitVersion, CompileNS: m.CompileNS, SetupNS: m.SetupNS, hashProfile: circuitHashProfile(c), paymentCommitment: isPaymentCircuit(c)}
	objects := map[string]io.ReaderFrom{}
	switch m.Backend {
	case "groth16":
		s.CS = groth16.NewCS(ecc.BN254)
		s.GPK = groth16.NewProvingKey(ecc.BN254)
		s.GVK = groth16.NewVerifyingKey(ecc.BN254)
		objects["pk.bin"] = s.GPK
		objects["vk.bin"] = s.GVK
	case "plonk":
		s.CS = plonk.NewCS(ecc.BN254)
		s.PPK = plonk.NewProvingKey(ecc.BN254)
		s.PVK = plonk.NewVerifyingKey(ecc.BN254)
		objects["pk.bin"] = s.PPK
		objects["vk.bin"] = s.PVK
	default:
		return nil, fmt.Errorf("unknown backend")
	}
	objects["ccs.bin"] = s.CS
	for name, obj := range objects {
		if err := readBinary(filepath.Join(directory, name), obj); err != nil {
			return nil, err
		}
	}
	if s.CS.GetNbConstraints() != m.Constraints {
		return nil, fmt.Errorf("constraint count mismatch")
	}
	return s, nil
}

type Proof struct {
	Backend           string
	G                 groth16.Proof
	P                 plonk.Proof
	Full, Public      witness.Witness
	ProveNS, VerifyNS int64
}

func (s *Suite) Prove(c frontend.Circuit) (*Proof, error) {
	d, err := descriptor(c)
	if err != nil || d != s.Descriptor {
		return nil, fmt.Errorf("assignment/circuit configuration mismatch")
	}
	w, err := frontend.NewWitness(c, ecc.BN254.ScalarField())
	if err != nil {
		return nil, err
	}
	public, err := w.Public()
	if err != nil {
		return nil, err
	}
	p := &Proof{Backend: s.Backend, Full: w, Public: public}
	start := time.Now()
	if s.Backend == "groth16" {
		if s.paymentCommitment {
			p.G, err = groth16.Prove(s.CS, s.GPK, w, backend.WithProverHashToFieldFunction(sha256.New()))
		} else {
			p.G, err = groth16.Prove(s.CS, s.GPK, w)
		}
	} else {
		p.P, err = plonk.Prove(s.CS, s.PPK, w)
	}
	p.ProveNS = time.Since(start).Nanoseconds()
	if err != nil {
		return nil, err
	}
	start = time.Now()
	err = s.Verify(p, public)
	p.VerifyNS = time.Since(start).Nanoseconds()
	return p, err
}
func (s *Suite) Verify(p *Proof, public witness.Witness) error {
	if s == nil || p == nil || public == nil {
		return fmt.Errorf("missing verifier, proof or public witness")
	}
	if p.Backend != s.Backend {
		return fmt.Errorf("backend mismatch")
	}
	if s.Backend == "groth16" {
		if p.G == nil || s.GVK == nil {
			return fmt.Errorf("missing Groth16 proof or key")
		}
		if s.paymentCommitment {
			return groth16.Verify(p.G, s.GVK, public, backend.WithVerifierHashToFieldFunction(sha256.New()))
		}
		return groth16.Verify(p.G, s.GVK, public)
	}
	if s.Backend != "plonk" || p.P == nil || s.PVK == nil {
		return fmt.Errorf("unsupported backend or missing PLONK proof or key")
	}
	return plonk.Verify(p.P, s.PVK, public)
}
func (p *Proof) Save(directory string) (map[string]Artifact, error) {
	if err := os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	var proof io.WriterTo = p.G
	if p.Backend == "plonk" {
		proof = p.P
	}
	out := map[string]Artifact{}
	for name, obj := range map[string]io.WriterTo{"proof.bin": proof, "witness.bin": p.Full, "public.bin": p.Public} {
		path := filepath.Join(directory, name)
		if err := writeBinary(path, obj); err != nil {
			return nil, err
		}
		a, err := fileArtifact(path)
		if err != nil {
			return nil, err
		}
		out[name] = a
	}
	return out, nil
}
func (s *Suite) LoadProof(directory string, files map[string]Artifact) (*Proof, error) {
	p := &Proof{Backend: s.Backend}
	var err error
	p.Full, err = witness.New(ecc.BN254.ScalarField())
	if err != nil {
		return nil, err
	}
	p.Public, err = witness.New(ecc.BN254.ScalarField())
	if err != nil {
		return nil, err
	}
	var proof io.ReaderFrom
	if s.Backend == "groth16" {
		p.G = groth16.NewProof(ecc.BN254)
		proof = p.G
	} else {
		p.P = plonk.NewProof(ecc.BN254)
		proof = p.P
	}
	for name, obj := range map[string]io.ReaderFrom{"proof.bin": proof, "witness.bin": p.Full, "public.bin": p.Public} {
		path := filepath.Join(directory, name)
		a, err := fileArtifact(path)
		if err != nil {
			return nil, err
		}
		if a != files[name] {
			return nil, fmt.Errorf("%s digest mismatch", name)
		}
		if err := readBinary(path, obj); err != nil {
			return nil, err
		}
	}
	fullPublic, err := p.Full.Public()
	if err != nil {
		return nil, err
	}
	a, err := fullPublic.MarshalBinary()
	if err != nil {
		return nil, err
	}
	b, err := p.Public.MarshalBinary()
	if err != nil {
		return nil, err
	}
	if string(a) != string(b) {
		return nil, fmt.Errorf("full/public witness mismatch")
	}
	return p, s.Verify(p, p.Public)
}
func (s *Suite) ExportSolidity(path string) error {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	err = s.exportSolidity(f)
	closeErr := f.Close()
	if err != nil {
		return err
	}
	return closeErr
}

// ExportPaymentVerifier exports the uncompressed proof interface used by RoundVerifier.
// Its deployed bytecode must be bound as part of the payment verification key.
func (s *Suite) ExportPaymentVerifier(path string) error {
	if s.Backend != "groth16" || !s.paymentCommitment {
		return fmt.Errorf("compact payment verifier requires a Groth16 payment suite")
	}
	var source bytes.Buffer
	if err := s.exportSolidity(&source); err != nil {
		return err
	}
	// gnark's pinned BN254 template places both optional compression entry points
	// immediately before the uncompressed verifier. Reject unexpected templates.
	const compressed = "    /// Compress a proof."
	const uncompressed = "    /// Verify an uncompressed Groth16 proof."
	code := source.Bytes()
	start := bytes.Index(code, []byte(compressed))
	end := bytes.Index(code, []byte(uncompressed))
	if start < 0 || end <= start ||
		!bytes.Contains(code[start:end], []byte("function compressProof(")) ||
		!bytes.Contains(code[start:end], []byte("function verifyCompressedProof(")) ||
		bytes.Count(code, []byte("function compressProof(")) != 1 ||
		bytes.Count(code, []byte("function verifyCompressedProof(")) != 1 ||
		bytes.Contains(code[start:end], []byte("function verifyProof(")) ||
		!bytes.Contains(code[end:], []byte("function verifyProof(")) {
		return fmt.Errorf("unexpected gnark BN254 payment verifier template")
	}
	compact := append(code[:start], code[end:]...)
	const notice = `/// @notice Supports verifying Groth16 proofs. Proofs can be in uncompressed
/// (256 bytes + optional commitments) and compressed (128 bytes) format.
/// Uncompressed proofs are passed as bytes calldata matching the output of
/// MarshalSolidity(). A view function is provided to compress proofs.
/// @notice See <https://2π.com/23/bn254-compression> for further explanation.`
	const paymentNotice = `/// @notice Accepts uncompressed Groth16 proofs as bytes calldata matching the
/// output of MarshalSolidity().`
	if bytes.Count(compact, []byte(notice)) != 1 {
		return fmt.Errorf("unexpected gnark BN254 payment verifier notice")
	}
	compact = bytes.Replace(compact, []byte(notice), []byte(paymentNotice), 1)
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	_, err = f.Write(compact)
	closeErr := f.Close()
	if err != nil {
		return err
	}
	return closeErr
}

func (s *Suite) exportSolidity(w io.Writer) error {
	if s.Backend == "groth16" {
		if s.paymentCommitment {
			return s.GVK.ExportSolidity(w, solidity.WithHashToFieldFunction(sha256.New()), solidity.WithPragmaVersion("^0.8.28"))
		}
		return s.GVK.ExportSolidity(w)
	}
	return s.PVK.ExportSolidity(w)
}
func (p *Proof) SolidityProof() ([]byte, error) {
	var proof any = p.G
	if p.Backend == "plonk" {
		proof = p.P
	}
	v, ok := proof.(interface{ MarshalSolidity() []byte })
	if !ok {
		return nil, fmt.Errorf("Solidity encoding unavailable")
	}
	return v.MarshalSolidity(), nil
}
func (p *Proof) Inputs() []*big.Int {
	v := p.Public.Vector().(fr.Vector)
	out := make([]*big.Int, len(v))
	for j := range v {
		out[j] = new(big.Int)
		v[j].BigInt(out[j])
	}
	return out
}

// CHPublic decodes precisely the witness vector used for proof verification.
func (p *Proof) CHPublic(config CHConfig) (*CHCircuit, error) {
	if p == nil || p.Public == nil {
		return nil, fmt.Errorf("missing public witness")
	}
	inputs := p.Inputs()
	vector := make([]frontend.Variable, len(inputs))
	for j, n := range inputs {
		vector[j] = n
	}
	return DecodeCHPublic(config, vector)
}

// The algorithm is compile-time configuration, not a substring in an untrusted label.
func isPaymentCircuit(c frontend.Circuit) bool {
	_, ok := c.(*payment.Circuit)
	return ok
}

func circuitHashProfile(c frontend.Circuit) string {
	if p, ok := c.(*payment.Circuit); ok {
		profile, _ := p.Algorithm.Profile() // descriptor validates the algorithm first.
		return profile
	}
	return HashProfile
}
