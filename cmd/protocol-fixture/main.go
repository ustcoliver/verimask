// protocol-fixture generates synthetic local protocol material from fresh keys.
package main

import (
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"strings"

	"github.com/consensys/gnark/logger"
	vm "github.com/ustcoliver/verimask/circuits"
	"github.com/ustcoliver/verimask/payment"
)

func keys(args []string) error {
	f := flag.NewFlagSet("keys", flag.ContinueOnError)
	out := f.String("out", "", "New private payment-suite directory")
	algorithm := f.String("algorithm", string(payment.DefaultAlgorithm), "sha256 or keccak256")
	if err := f.Parse(args); err != nil {
		return err
	}
	if *out == "" {
		return fmt.Errorf("keys requires --out")
	}
	a := payment.Algorithm(*algorithm)
	if err := a.Validate(); err != nil {
		return err
	}
	if _, err := os.Stat(*out); !os.IsNotExist(err) {
		return fmt.Errorf("output must not exist")
	}
	if err := os.MkdirAll(filepath.Dir(*out), 0700); err != nil {
		return err
	}
	suite, err := vm.TestSetup("groth16", &payment.Circuit{Algorithm: a})
	if err != nil {
		return err
	}
	m, err := suite.Save(*out)
	if err != nil {
		return err
	}
	if err := suite.ExportPaymentVerifier(filepath.Join(*out, "PaymentVerifier.sol")); err != nil {
		return err
	}
	ccs, _ := hex.DecodeString(m.Files["ccs.bin"].SHA256)
	id := vm.ABIHash(vm.B32(vm.Keccak([]byte(suite.Descriptor))), vm.B32(ccs))
	abs, err := filepath.Abs(*out)
	if err != nil {
		return err
	}
	info := map[string]any{"algorithm": a, "suite": abs, "circuit_id": vm.Hex(id),
		"vk_sha256": m.Files["vk.bin"].SHA256, "setup_scope": "local test setup only"}
	raw, _ := json.MarshalIndent(info, "", "  ")
	if err := os.WriteFile(filepath.Join(*out, "info.json"), append(raw, '\n'), 0600); err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(info)
}

func generate(args []string) error {
	f := flag.NewFlagSet("generate", flag.ContinueOnError)
	out := f.String("out", "", "New protocol output directory")
	algorithm := f.String("algorithm", string(payment.DefaultAlgorithm), "sha256 or keccak256")
	pcPath := f.String("payment-config", "", "Trusted payment suite and deployed verifier binding")
	cache := f.String("cache", "", "Optional reusable data suites, named ch0..ch3 and ro")
	vc := f.String("vc", "", "VC address; synthetic default for Foundry tests")
	dc := f.String("dc", "", "Data contract address; synthetic default for Foundry tests")
	keysFrom := f.String("keys-from", "", "Earlier synthetic fixture supplying the same signing roles")
	base := f.Uint64("base-time", 100, "Synthetic session base timestamp")
	cutoff := f.Uint64("cutoff", 10, "Finalized root snapshot block")
	nonce := f.Uint64("nonce-start", 0, "Initial persistent owner nonce")
	chain := f.Uint64("chain-id", 31337, "Chain ID for signatures")
	rounds := f.Int("rounds", 3, "Number of rounds, 1..1024")
	sessions := f.Int("sessions", 2, "Number of synthetic sessions, 1..8")
	seed := f.String("batch-seed", "", "Optional fixed 32-byte seed for synthetic batches only")
	activation := f.String("activation-file", "", "Optional local controller handshake")
	fault := f.String("last-fault", "", "Authenticated final-round test fault")
	limit := f.Int("delivery-rounds", 0, "Optional delivery prefix length")
	cases := f.String("session-cases", "", "Comma-separated authenticated test cases")
	confirm := f.Uint64("confirm-window", 10, "Synthetic confirmation window")
	if err := f.Parse(args); err != nil {
		return err
	}
	if *out == "" || *pcPath == "" {
		return fmt.Errorf("generate requires --out and --payment-config")
	}
	a := payment.Algorithm(*algorithm)
	if err := a.Validate(); err != nil {
		return err
	}
	var pc struct {
		Algorithm payment.Algorithm `json:"algorithm"`
		Suite     string            `json:"suite"`
		Key       []*big.Int        `json:"key"`
	}
	if err := vm.ReadRoundJSON(*pcPath, &pc); err != nil {
		return err
	}
	if pc.Algorithm != a || len(pc.Key) != 3 {
		return fmt.Errorf("payment configuration algorithm or binding differs")
	}
	options := vm.ProtocolOptions{PaymentAlgorithm: a, PaymentSuite: pc.Suite, PaymentKey: pc.Key,
		KeysFrom: *keysFrom, BaseTime: *base, Cutoff: *cutoff, StartNonce: *nonce, ChainID: *chain,
		Rounds: *rounds, Sessions: *sessions, ActivationFile: *activation, LastFault: *fault,
		DeliveryRounds: *limit, ConfirmWindow: *confirm}
	parse := func(s string) ([]byte, error) { return hex.DecodeString(strings.TrimPrefix(s, "0x")) }
	var err error
	if *vc != "" {
		options.VC, err = parse(*vc)
		if err != nil {
			return err
		}
	}
	if *dc != "" {
		options.DC, err = parse(*dc)
		if err != nil {
			return err
		}
	}
	if *seed != "" {
		options.BatchSeed, err = parse(*seed)
		if err != nil {
			return err
		}
	}
	if *cases != "" {
		options.SessionCases = strings.Split(*cases, ",")
	}
	if err := os.MkdirAll(filepath.Dir(*out), 0700); err != nil {
		return err
	}
	return vm.PrepareProtocolWithOptions(*cache, *out, filepath.Join(*out, "Poseidon2.sol"), options)
}

func main() {
	logger.Disable()
	var err error
	if len(os.Args) < 2 {
		err = fmt.Errorf("usage: protocol-fixture keys|generate [options]")
	} else {
		switch os.Args[1] {
		case "keys":
			err = keys(os.Args[2:])
		case "generate":
			err = generate(os.Args[2:])
		default:
			err = fmt.Errorf("unknown command")
		}
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
