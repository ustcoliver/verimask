// proof-demo separates payment proof generation from public-only verification.
package main

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"

	vm "github.com/ustcoliver/verimask/circuits"
	"github.com/ustcoliver/verimask/payment"

	"github.com/consensys/gnark/logger"
)

type trustedInput struct {
	Version   int                  `json:"version"`
	Algorithm payment.Algorithm    `json:"algorithm"`
	Anchor    string               `json:"anchor_hex"`
	Verifier  vm.VerifierReference `json:"verifier"`
}

func writeJSON(path string, value any) error {
	raw, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(raw, '\n'), 0600)
}

func readJSON(path string, value any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Size() > 1<<20 {
		return fmt.Errorf("invalid JSON file size or type")
	}
	d := json.NewDecoder(f)
	d.DisallowUnknownFields()
	if err := d.Decode(value); err != nil {
		return err
	}
	if err := d.Decode(new(any)); err != io.EOF {
		return fmt.Errorf("trailing JSON data")
	}
	return nil
}

func generate(args []string) error {
	flags := flag.NewFlagSet("generate", flag.ContinueOnError)
	algorithmFlag := flags.String("algorithm", string(payment.DefaultAlgorithm), "sha256 or keccak256")
	backend := flags.String("backend", "groth16", "groth16 or plonk")
	out := flags.String("out", "", "New output directory")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if *out == "" || flags.NArg() != 0 {
		return fmt.Errorf("generate requires --out and no positional arguments")
	}
	algorithm := payment.Algorithm(*algorithmFlag)
	if err := algorithm.Validate(); err != nil {
		return err
	}
	if *backend != "groth16" && *backend != "plonk" {
		return fmt.Errorf("unsupported backend")
	}
	if err := os.MkdirAll(filepath.Dir(*out), 0700); err != nil {
		return err
	}
	if err := os.Mkdir(*out, 0700); err != nil {
		return err
	}
	status := filepath.Join(*out, "status.json")
	if err := writeJSON(status, map[string]any{"complete": false}); err != nil {
		return err
	}
	private := filepath.Join(*out, "private")
	public := filepath.Join(*out, "public")
	for _, dir := range []string{private, public} {
		if err := os.Mkdir(dir, 0700); err != nil {
			return err
		}
	}
	var token payment.Token
	if _, err := rand.Read(token[:]); err != nil {
		return err
	}
	anchor, err := payment.Hash(algorithm, token)
	if err != nil {
		return err
	}
	shape := &payment.Circuit{Algorithm: algorithm}
	suite, err := vm.TestSetup(*backend, shape)
	if err != nil {
		return err
	}
	if _, err := suite.Save(filepath.Join(private, "keys")); err != nil {
		return err
	}
	assignment, err := payment.Assignment(algorithm, anchor, token)
	if err != nil {
		return err
	}
	proof, err := suite.Prove(assignment)
	if err != nil {
		return err
	}
	if _, err := proof.Save(filepath.Join(private, "proof")); err != nil {
		return err
	}
	trusted, err := suite.SaveVerifier(filepath.Join(public, "verifier"), shape)
	if err != nil {
		return err
	}
	files, err := proof.SavePublic(filepath.Join(public, "proof"))
	if err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(public, "files.json"), files); err != nil {
		return err
	}
	if err := suite.ExportSolidity(filepath.Join(public, "Verifier.sol")); err != nil {
		return err
	}
	encodedProof, err := proof.SolidityProof()
	if err != nil {
		return err
	}
	inputs := make([]string, len(proof.Inputs()))
	for i, n := range proof.Inputs() {
		inputs[i] = n.String()
	}
	if err := writeJSON(filepath.Join(public, "solidity-proof.json"), map[string]any{
		"proof_hex": hex.EncodeToString(encodedProof), "public_inputs": inputs,
	}); err != nil {
		return err
	}
	input := trustedInput{Version: 1, Algorithm: algorithm, Anchor: hex.EncodeToString(anchor[:]), Verifier: trusted}
	if err := writeJSON(filepath.Join(*out, "trusted.json"), input); err != nil {
		return err
	}
	if err := writeJSON(status, map[string]any{"complete": true, "setup_scope": "local test setup only"}); err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{
		"complete": true, "algorithm": algorithm, "backend": *backend,
		"public_inputs": len(proof.Inputs()), "proof_bytes": files["proof.bin"].Bytes,
		"setup_scope": "local test setup only",
	})
}

func verify(args []string) error {
	flags := flag.NewFlagSet("verify", flag.ContinueOnError)
	bundle := flags.String("bundle", "", "Public bundle directory")
	trustedPath := flags.String("trusted", "", "Independently trusted reference and expected anchor")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if *bundle == "" || *trustedPath == "" || flags.NArg() != 0 {
		return fmt.Errorf("verify requires --bundle and --trusted, with no positional arguments")
	}
	var input trustedInput
	if err := readJSON(*trustedPath, &input); err != nil {
		return err
	}
	if input.Version != 1 {
		return fmt.Errorf("unsupported trusted input version")
	}
	if err := input.Algorithm.Validate(); err != nil {
		return err
	}
	raw, err := hex.DecodeString(input.Anchor)
	if err != nil || len(raw) != 32 {
		return fmt.Errorf("expected anchor must encode 32 bytes")
	}
	var anchor payment.Token
	copy(anchor[:], raw)
	shape := &payment.Circuit{Algorithm: input.Algorithm}
	verifier, err := vm.LoadPublicVerifier(filepath.Join(*bundle, "verifier"), shape, input.Verifier)
	if err != nil {
		return err
	}
	var files map[string]vm.Artifact
	if err := readJSON(filepath.Join(*bundle, "files.json"), &files); err != nil {
		return err
	}
	proof, err := verifier.LoadProof(filepath.Join(*bundle, "proof"), files)
	if err != nil {
		return err
	}
	if err := payment.CheckPublicInputs(proof.Inputs(), anchor); err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{
		"verified": true, "algorithm": input.Algorithm, "backend": input.Verifier.Backend,
		"public_inputs": len(proof.Inputs()), "proof_bytes": files["proof.bin"].Bytes,
	})
}

func main() {
	logger.Disable()
	var err error
	if len(os.Args) < 2 {
		err = fmt.Errorf("usage: proof-demo generate|verify [options]")
	} else {
		switch os.Args[1] {
		case "generate":
			err = generate(os.Args[2:])
		case "verify":
			err = verify(os.Args[2:])
		default:
			err = fmt.Errorf("unknown command %q", os.Args[1])
		}
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
