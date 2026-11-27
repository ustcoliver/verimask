// Fresh plain-key Groth16/PLONK CH/RO fixtures for generic-verifier measurements.
package main

import (
	"encoding/hex"
	"encoding/json"
	"flag"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/logger"
	vm "github.com/ustcoliver/verimask/circuits"
	"math/big"
	"os"
	"path/filepath"
)

func must(e error) {
	if e != nil {
		panic(e)
	}
}
func main() {
	logger.Disable()
	out := flag.String("out", "", "New output directory")
	chIndex := flag.Int("ch-index", 1, "CH circuit index from SmokeFixture (1 matches Table III 5-input CH)")
	flag.Parse()
	must(os.Mkdir(*out, 0700))
	schema, data, chs, params, ro := vm.SmokeFixture()
	if *chIndex < 0 || *chIndex >= len(chs) {
		panic("invalid ch-index")
	}
	b, e := vm.BuildBatch(schema, data)
	must(e)
	cases := []map[string]any{}
	for _, backend := range []string{"groth16", "plonk"} {
		for _, kind := range []string{"ch", "ro"} {
			var shape, assignment frontend.Circuit
			if kind == "ch" {
				shape, e = vm.NewCH(chs[*chIndex])
				must(e)
				l, e := b.Leaf(0, 0, chs[*chIndex].Object)
				must(e)
				in, e := vm.BatchCHInput(l, vm.Int(123), vm.Int(456), 1, 0)
				must(e)
				assignment, _, e = vm.AssignCH(chs[*chIndex], params[*chIndex], in)
				must(e)
			} else {
				shape, e = vm.NewRO(ro)
				must(e)
				assignment, e = vm.AssignRO(ro, b, 0, 0, vm.Int(456), []*big.Int{vm.Int(9), b.Root, vm.Int(10)}, 1)
				must(e)
			}
			suite, e := vm.TestSetup(backend, shape)
			must(e)
			proof, e := suite.Prove(assignment)
			must(e)
			dir := filepath.Join(*out, backend+"-"+kind)
			must(os.Mkdir(dir, 0700))
			must(suite.ExportSolidity(filepath.Join(dir, "Verifier.sol")))
			bytes, e := proof.SolidityProof()
			must(e)
			row := map[string]any{"backend": backend, "circuit": kind, "proof": "0x" + hex.EncodeToString(bytes), "inputs": proof.Inputs()}
			if backend == "groth16" {
				key, e := vm.EthereumKey(suite)
				must(e)
				row["key"] = key
			}
			cases = append(cases, row)
		}
	}
	raw, e := json.MarshalIndent(cases, "", "  ")
	must(e)
	must(os.WriteFile(filepath.Join(*out, "cases.json"), append(raw, '\n'), 0600))
}
