// Actual VED CH/RO scheduling experiment; no PC, signatures, chain or network.
package main

import (
	"crypto/sha256"
	"encoding/gob"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/backend/groth16"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/logger"
	verimask "github.com/ustcoliver/verimask/circuits"
	"github.com/ustcoliver/verimask/payment"
	"math/big"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strconv"
	"syscall"
	"time"
	"unsafe"
)

func must(e error) {
	if e != nil {
		panic(e)
	}
}
func read(p string, v any) { b, e := os.ReadFile(p); must(e); must(json.Unmarshal(b, v)) }
func write(p string, v any) {
	b, e := json.MarshalIndent(v, "", "  ")
	must(e)
	must(os.WriteFile(p+".tmp", append(b, '\n'), 0600))
	must(os.Rename(p+".tmp", p))
}
func cpu() float64 {
	var r syscall.Rusage
	must(syscall.Getrusage(syscall.RUSAGE_SELF, &r))
	return float64(r.Utime.Sec+r.Stime.Sec) + float64(r.Utime.Usec+r.Stime.Usec)/1e6
}
func monotonicNS() int64 {
	var ts syscall.Timespec
	// CLOCK_MONOTONIC_RAW (4) avoids NTP/hypervisor slew shared by CLOCK_REALTIME and CLOCK_MONOTONIC.
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 4, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		panic(errno)
	}
	return int64(ts.Sec)*1e9 + int64(ts.Nsec)
}
func val(v frontend.Variable) *big.Int {
	switch n := v.(type) {
	case *big.Int:
		return new(big.Int).Set(n)
	case fr.Element:
		r := new(big.Int)
		n.BigInt(r)
		return r
	case int:
		return big.NewInt(int64(n))
	case uint64:
		return new(big.Int).SetUint64(n)
	default:
		panic(fmt.Sprintf("unsupported public %T", v))
	}
}

type batchPlan struct {
	Request      verimask.RoundRequest `json:"request"`
	SelectionSHA string                `json:"selection_sha256"`
}
type task struct {
	Record int `json:"record"`
	Slot   int `json:"slot"`
}

var activeGPU *gpuProver

type timing struct{ WitnessNS, ProveNS int64 }

type spec struct {
	GPU    bool   `json:"gpu"`
	Device int    `json:"device"`
	ID     int    `json:"id"`
	Role   string `json:"role"`
	Gate   string `json:"gate"`
	Tasks  []task `json:"tasks"`
}
type item struct {
	Record       int                          `json:"record"`
	Slot         int                          `json:"slot"`
	Kind         string                       `json:"kind"`
	AssignmentNS int64                        `json:"assignment_ns"`
	WitnessNS    int64                        `json:"witness_ns"`
	ProveNS      int64                        `json:"prove_ns"`
	EndNS        int64                        `json:"end_unix_ns"`
	EndMonoNS    int64                        `json:"end_monotonic_ns"`
	Directory    string                       `json:"directory"`
	Files        map[string]verimask.Artifact `json:"files"`
	Output       []verimask.Value             `json:"output,omitempty"`
	Opening      *big.Int                     `json:"opening,omitempty"`
	Proof        *verimask.Proof              `json:"-"`
}

func loadInput(dir string, index int, sel selection) prepared {
	f, e := os.Open(filepath.Join(dir, fmt.Sprintf("%04d.gob", index)))
	must(e)
	defer f.Close()
	var x prepared
	must(gob.NewDecoder(f).Decode(&x))
	c, e := configuration(sel)
	must(e)
	if !reflect.DeepEqual(x.Selection, sel.Records[index]) || !reflect.DeepEqual(x.RO.Config, c.RO) || len(x.Leaves) != len(c.CH) {
		panic("prepared selection mismatch")
	}
	return x
}
func generate(t task, x prepared, c config, p batchPlan, s *verimask.Suite) item {
	start := time.Now()
	it := item{Record: t.Record, Slot: t.Slot, Kind: "CH"}
	var a frontend.Circuit
	if t.Slot < 0 {
		it.Kind = "RO"
		x.RO.Tau = p.Request.Tau
		for j, l := range x.Leaves {
			h, e := verimask.Hash(verimask.TagSessionDigest, l.Hash, p.Request.Tau)
			must(e)
			x.RO.Digests[j] = h
		}
		a = x.RO
	} else {
		in, e := verimask.BatchCHInput(x.Leaves[t.Slot], p.Request.SID, p.Request.Tau, p.Request.Round, uint64(t.Record*len(c.CH)+t.Slot))
		must(e)
		assigned, out, e := verimask.AssignCH(c.CH[t.Slot], c.Params[t.Slot], in)
		must(e)
		a = assigned
		it.Output = out
		it.Opening = in.Opening
	}
	it.AssignmentNS = time.Since(start).Nanoseconds()
	if it.Kind == "RO" && activeGPU != nil {
		tm := timing{}
		proof, e := activeGPU.prove(s, a, &tm)
		must(e)
		it.WitnessNS, it.ProveNS = tm.WitnessNS, tm.ProveNS
		it.Proof = proof
		it.EndNS = time.Now().UnixNano()
		it.EndMonoNS = monotonicNS()
		return it
	}
	start = time.Now()
	w, e := frontend.NewWitness(a, ecc.BN254.ScalarField())
	must(e)
	pub, e := w.Public()
	must(e)
	it.WitnessNS = time.Since(start).Nanoseconds()
	start = time.Now()
	proof, e := groth16.Prove(s.CS, s.GPK, w)
	must(e)
	it.ProveNS = time.Since(start).Nanoseconds()
	it.EndNS = time.Now().UnixNano()
	it.EndMonoNS = monotonicNS()
	it.Proof = &verimask.Proof{Backend: "groth16", G: proof, Public: pub}
	return it
}
func name(slot int) string {
	if slot < 0 {
		return "ro"
	}
	return fmt.Sprintf("ch%d", slot)
}
func gate(path string) (int64, int64) {
	deadline := time.Now().Add(30 * time.Minute)
	for {
		b, e := os.ReadFile(path)
		if e == nil {
			var x map[string]int64
			must(json.Unmarshal(b, &x))
			target := x["start_unix_ns"]
			if targetMono := x["start_monotonic_ns"]; targetMono > 0 {
				if left := targetMono - monotonicNS(); left > 0 {
					time.Sleep(time.Duration(left))
				}
				return target, targetMono
			}
			if left := time.Until(time.Unix(0, target)); left > 0 {
				time.Sleep(left)
			}
			return target, 0
		}
		if time.Now().After(deadline) {
			panic("barrier timeout " + path)
		}
		time.Sleep(2 * time.Millisecond)
	}
}
func worker(sel selection, setup, prep, out, planPath, specPath string) {
	load := time.Now()
	var p batchPlan
	read(planPath, &p)
	validatePlan(sel, p)
	var sp spec
	read(specPath, &sp)
	if len(sp.Tasks) == 0 {
		panic("empty worker")
	}
	c, e := configuration(sel)
	must(e)
	sh, e := shapes(c)
	must(e)
	needed := map[string]bool{}
	inputs := map[int]prepared{}
	for _, t := range sp.Tasks {
		if t.Slot == -2 {
			for j := 0; j < len(c.CH); j++ {
				needed[name(j)] = true
			}
			needed["ro"] = true
		} else {
			needed[name(t.Slot)] = true
		}
		if _, ok := inputs[t.Record]; !ok {
			inputs[t.Record] = loadInput(prep, t.Record, sel)
		}
	}
	suites := map[string]*verimask.Suite{}
	for n := range needed {
		s, e := verimask.LoadSuite(filepath.Join(setup, n), sh[n])
		must(e)
		if s.Backend != "groth16" {
			panic("backend mismatch")
		}
		suites[n] = s
	}
	if sp.GPU {
		if sp.Role != "ro" {
			panic("GPU is only enabled for RO")
		}
		activeGPU, e = newGPU(suites["ro"], filepath.Join(setup, "ro/pk.bin"), sp.Device)
		must(e)
		defer activeGPU.close()
	}
	// One fresh, verified warmup for each loaded circuit, before any timing gate.
	for n, s := range suites {
		slot := -1
		if n != "ro" {
			slot, e = strconv.Atoi(n[2:])
			must(e)
		}
		t := task{sp.Tasks[0].Record, slot}
		it := generate(t, inputs[t.Record], c, p, s)
		must(s.Verify(it.Proof, it.Proof.Public))
	}
	runtime.GC()
	write(filepath.Join(out, fmt.Sprintf("ready-%03d.json", sp.ID)), map[string]any{"ready": true, "num_cpu": runtime.NumCPU(), "gomaxprocs": runtime.GOMAXPROCS(0), "load_and_warmup_ns": time.Since(load).Nanoseconds(), "warmups": len(suites)})
	scheduled, scheduledMono := gate(filepath.Join(out, sp.Gate))
	start := time.Now().UnixNano()
	startMono := monotonicNS()
	before := cpu()
	items := []item{}
	for _, t := range sp.Tasks {
		if t.Slot == -2 {
			for j := 0; j < len(c.CH); j++ {
				items = append(items, generate(task{t.Record, j}, inputs[t.Record], c, p, suites[name(j)]))
			}
			items = append(items, generate(task{t.Record, -1}, inputs[t.Record], c, p, suites["ro"]))
		} else {
			items = append(items, generate(t, inputs[t.Record], c, p, suites[name(t.Slot)]))
		}
	}
	if activeGPU != nil {
		must(activeGPU.sync())
	}
	end := time.Now().UnixNano()
	endMono := monotonicNS()
	used := cpu() - before
	stats := map[string]any{"complete": false, "id": sp.ID, "role": sp.Role, "num_cpu": runtime.NumCPU(), "gomaxprocs": runtime.GOMAXPROCS(0), "scheduled_start_unix_ns": scheduled, "scheduled_start_monotonic_ns": scheduledMono, "generation_start_unix_ns": start, "generation_start_monotonic_ns": startMono, "generation_end_unix_ns": end, "generation_end_monotonic_ns": endMono, "generation_cpu_seconds": used, "items": items, "compile_calls": 0, "setup_calls": 0}
	write(filepath.Join(out, fmt.Sprintf("generated-%03d.json", sp.ID)), map[string]any{"start": start, "end": end, "count": len(items)})
	gate(filepath.Join(out, "EXPORT.json"))
	for i := range items {
		it := &items[i]
		s := suites[name(it.Slot)]
		must(s.Verify(it.Proof, it.Proof.Public))
		id := fmt.Sprintf("ch-%06d", it.Record*len(c.CH)+it.Slot)
		if it.Slot < 0 {
			id = fmt.Sprintf("ro-%06d", it.Record)
		}
		it.Directory = filepath.Join("proofs", id)
		files, e := it.Proof.SavePublic(filepath.Join(out, it.Directory))
		must(e)
		it.Files = files
		it.Proof = nil
	}
	stats["items"] = items
	stats["complete"] = true
	write(filepath.Join(out, fmt.Sprintf("worker-%03d.json", sp.ID)), stats)
}
func verify(sel selection, setup, prep, out, planPath string) {
	var p batchPlan
	read(planPath, &p)
	validatePlan(sel, p)
	c, e := configuration(sel)
	must(e)
	sh, e := shapes(c)
	must(e)
	var trusted verimask.RoundReceiverConfig
	read(filepath.Join(setup, "trusted/keys.json"), &trusted)
	vs := map[string]*verimask.PublicVerifier{}
	for j := 0; j < len(c.CH); j++ {
		v, e := verimask.LoadPublicVerifier(filepath.Join(setup, "trusted", name(j)), sh[name(j)], trusted.CH[j])
		must(e)
		vs[name(j)] = v
	}
	vs["ro"], e = verimask.LoadPublicVerifier(filepath.Join(setup, "trusted/ro"), sh["ro"], trusted.RO)
	must(e)
	index := map[string]item{}
	paths, e := filepath.Glob(filepath.Join(out, "worker-*.json"))
	must(e)
	for _, path := range paths {
		var w struct {
			Complete bool   `json:"complete"`
			Items    []item `json:"items"`
		}
		read(path, &w)
		if !w.Complete {
			panic("incomplete worker")
		}
		for _, it := range w.Items {
			key := fmt.Sprintf("%d/%d", it.Record, it.Slot)
			if _, ok := index[key]; ok {
				panic("duplicate task")
			}
			if it.Record < 0 || it.Record >= p.Request.Records || it.Slot < -1 || it.Slot >= len(c.CH) {
				panic("unexpected task")
			}
			index[key] = it
		}
	}
	if len(index) != p.Request.Records*(len(c.CH)+1) {
		panic("proof coverage mismatch")
	}
	negative := map[string]bool{}
	for r := 0; r < p.Request.Records; r++ {
		x := loadInput(prep, r, sel)
		ri, ok := index[fmt.Sprintf("%d/-1", r)]
		if !ok {
			panic("missing RO")
		}
		rp, e := vs["ro"].LoadProof(filepath.Join(out, ri.Directory), ri.Files)
		must(e)
		rc, e := verimask.NewRO(c.RO)
		must(e)
		pub := rp.Inputs()
		rc.Tau = pub[0]
		for j, l := range x.Leaves {
			rc.Digests[j] = pub[j+1]
			expected, e := verimask.Hash(verimask.TagSessionDigest, l.Hash, p.Request.Tau)
			must(e)
			if val(rc.Digests[j]).Cmp(expected) != 0 {
				panic("RO/source mismatch")
			}
		}
		for j := range c.Roots {
			rc.Roots[j] = pub[1+len(rc.Digests)+j]
		}
		for j := 0; j < len(c.CH); j++ {
			it, ok := index[fmt.Sprintf("%d/%d", r, j)]
			if !ok {
				panic("missing CH")
			}
			cp, e := vs[name(j)].LoadProof(filepath.Join(out, it.Directory), it.Files)
			must(e)
			cc, e := cp.CHPublic(c.CH[j])
			must(e)
			must(verimask.CheckRequest(cc, rc, j, c.CH[j], c.Params[j], c.RO, c.Roots, p.Request.SID, p.Request.Tau, p.Request.Round, uint64(r*len(c.CH)+j)))
			expected, e := verimask.MaskOutput(c.CH[j], c.Params[j], x.Leaves[j].Value)
			must(e)
			if !reflect.DeepEqual(expected, it.Output) {
				panic("delivery/source mismatch")
			}
			in := verimask.CHInput{SID: p.Request.SID, Round: p.Request.Round, ObjectIndex: uint64(r*len(c.CH) + j), Opening: it.Opening}
			commit, e := verimask.OutputCommitment(c.CH[j], in, it.Output)
			must(e)
			if commit.Cmp(val(cc.Commitment)) != 0 {
				panic("opening mismatch")
			}
			if r == 0 && j == 0 {
				if verimask.CheckRequest(cc, rc, j, c.CH[j], c.Params[j], c.RO, c.Roots, p.Request.SID, p.Request.Tau, p.Request.Round+1, 0) == nil {
					panic("wrong round accepted")
				}
				negative["wrong_round"] = true
				in.Opening = new(big.Int).Add(in.Opening, big.NewInt(1))
				bad, e := verimask.OutputCommitment(c.CH[j], in, it.Output)
				must(e)
				if bad.Cmp(commit) == 0 {
					panic("wrong opening accepted")
				}
				negative["wrong_opening"] = true
				altered := append([]*big.Int{}, c.Roots...)
				altered[0] = big.NewInt(1)
				if verimask.CheckRequest(cc, rc, j, c.CH[j], c.Params[j], c.RO, altered, p.Request.SID, p.Request.Tau, p.Request.Round, 0) == nil {
					panic("wrong roots accepted")
				}
				negative["wrong_roots"] = true
				dir := filepath.Join(out, "invalid-proof")
				must(os.Mkdir(dir, 0700))
				files := map[string]verimask.Artifact{}
				for _, n := range []string{"proof.bin", "public.bin"} {
					b, e := os.ReadFile(filepath.Join(out, it.Directory, n))
					must(e)
					if n == "proof.bin" {
						b[len(b)-1] ^= 1
					}
					must(os.WriteFile(filepath.Join(dir, n), b, 0600))
					h := sha256.Sum256(b)
					files[n] = verimask.Artifact{Bytes: int64(len(b)), SHA256: hex.EncodeToString(h[:])}
				}
				if _, e = vs[name(j)].LoadProof(dir, files); e == nil {
					panic("invalid proof accepted")
				}
				negative["invalid_proof"] = true
			}
		}
	}
	write(filepath.Join(out, "verification.json"), map[string]any{"complete": true, "records": p.Request.Records, "ch": p.Request.Records * len(c.CH), "ro": p.Request.Records, "independent_vk_only": true, "request_link_source_output_opening_checks": true, "negative_checks": negative})
}
func main() {
	logger.Disable()
	gob.Register(&big.Int{})
	mode := flag.String("mode", "worker", "export,prepare,setup,plan,worker,verify")
	selectionPath := flag.String("selection", "", "frozen selection")
	setup := flag.String("setup", "", "matching keys")
	prep := flag.String("prepared", "", "prepared leaves")
	out := flag.String("out", "", "run output")
	planPath := flag.String("plan", "", "shared subset plan")
	specPath := flag.String("spec", "", "worker task specification")
	rawRoot := flag.String("raw-root", "", "staged existing monthly IMTs")
	allInput := flag.String("all-input", "", "all-field prepared input directory")
	count := flag.Int("records", 64, "records in a single subset")
	custom := flag.String("input", "", "Custom schema/datasets JSON for ingest mode; empty uses synthetic data")
	flag.Parse()
	if *mode == "ingest" {
		ingest(*custom, *out, *count)
		return
	}
	var sel selection
	read(*selectionPath, &sel)
	switch *mode {
	case "export":
		exportInputs(sel, *rawRoot, *out, *count)
	case "prepare":
		projectInputs(sel, *allInput, *prep)
	case "setup":
		setupFields(sel, *setup)
	case "plan":
		c, e := configuration(sel)
		must(e)
		sid, e := verimask.RandomBlind()
		must(e)
		tau, e := verimask.RandomBlind()
		must(e)
		if *count < 1 || *count > len(sel.Records) {
			panic("invalid records")
		}
		r := verimask.RoundRequest{SID: sid, Tau: tau, Round: 1, Records: *count, CH: c.CH, Parameters: c.Params, RO: c.RO, Roots: c.Roots, PaymentAlgorithm: payment.Keccak256, PaymentAnchor: big.NewInt(1)}
		must(r.Validate())
		b, e := os.ReadFile(*selectionPath)
		must(e)
		h := sha256.Sum256(b)
		if _, e = os.Stat(*planPath); !os.IsNotExist(e) {
			panic("plan exists")
		}
		write(*planPath, batchPlan{r, hex.EncodeToString(h[:])})
	case "worker":
		worker(sel, *setup, *prep, *out, *planPath, *specPath)
	case "verify":
		verify(sel, *setup, *prep, *out, *planPath)
	default:
		panic("unknown mode")
	}
}
