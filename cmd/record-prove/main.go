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
	"runtime/debug"
	"syscall"
	"time"
)

func must(e error) {
	if e != nil {
		panic(e)
	}
}
func read(p string, v any) { b, e := os.ReadFile(p); must(e); must(json.Unmarshal(b, v)) }
func writeJSON(p string, v any) error {
	b, e := json.MarshalIndent(v, "", "  ")
	if e != nil {
		return e
	}
	f, e := os.CreateTemp(filepath.Dir(p), filepath.Base(p)+".*.tmp")
	if e != nil {
		return e
	}
	defer os.Remove(f.Name())
	if _, e = f.Write(append(b, '\n')); e != nil {
		f.Close()
		return e
	}
	if e = f.Sync(); e != nil {
		f.Close()
		return e
	}
	if e = f.Close(); e != nil {
		return e
	}
	if e = os.Rename(f.Name(), p); e != nil {
		return e
	}
	d, e := os.Open(filepath.Dir(p))
	if e != nil {
		return e
	}
	defer d.Close()
	return d.Sync()
}
func write(p string, v any) { must(writeJSON(p, v)) }

var failurePhase = "startup"

func reportFailure(cause any, mode, out string) {
	value := map[string]any{"complete": false, "phase": failurePhase, "mode": mode,
		"error": fmt.Sprint(cause), "argv": os.Args, "pid": os.Getpid(),
		"unix_ns": time.Now().UnixNano(), "stack": string(debug.Stack())}
	inputs := map[string]string{}
	for _, name := range []string{"selection", "setup", "prepared", "plan", "spec"} {
		if option := flag.Lookup(name); option != nil {
			inputs[name] = option.Value.String()
		}
	}
	value["inputs"] = inputs
	b, _ := json.Marshal(value)
	fmt.Fprintln(os.Stderr, string(b))
	if info, err := os.Stat(out); err == nil && info.IsDir() {
		path := filepath.Join(out, fmt.Sprintf("failure-%s-%d.json", mode, os.Getpid()))
		if err := writeJSON(path, value); err != nil {
			fmt.Fprintln(os.Stderr, "cannot save failure context:", err)
		}
	}
}
func cpu() float64 {
	var r syscall.Rusage
	must(syscall.Getrusage(syscall.RUSAGE_SELF, &r))
	return float64(r.Utime.Sec+r.Stime.Sec) + float64(r.Utime.Usec+r.Stime.Usec)/1e6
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

type task struct {
	Record int `json:"record"`
	Slot   int `json:"slot"`
}

var activeGPU *gpuProver

type timing struct{ WitnessNS, ProveNS int64 }

type spec struct {
	GPU      bool          `json:"gpu"`
	Device   int           `json:"device"`
	ID       int           `json:"id"`
	Role     string        `json:"role"`
	Gate     string        `json:"gate"`
	Tasks    []task        `json:"tasks"`
	SharedRO *sharedROSpec `json:"shared_ro,omitempty"`
}
type item struct {
	Record       int                          `json:"record"`
	Slot         int                          `json:"slot"`
	Kind         string                       `json:"kind"`
	StartNS      int64                        `json:"start_unix_ns"`
	AssignmentNS int64                        `json:"assignment_ns"`
	WitnessNS    int64                        `json:"witness_ns"`
	ProveNS      int64                        `json:"prove_ns"`
	EndNS        int64                        `json:"end_unix_ns"`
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
	if !reflect.DeepEqual(x.Selection, sel.Records[index]) {
		panic("prepared selection mismatch")
	}
	return x
}
func generate(t task, x prepared, c config, p batchPlan, s *verimask.Suite) item {
	start := time.Now()
	r, record := p.requestForRecord(t.Record)
	it := item{Record: t.Record, Slot: t.Slot, Kind: "CH", StartNS: start.UnixNano()}
	var a frontend.Circuit
	if t.Slot < 0 {
		it.Kind = "RO"
		x.RO.Tau = r.Tau
		for j, l := range x.Leaves {
			h, e := verimask.Hash(verimask.TagSessionDigest, l.Hash, r.Tau)
			must(e)
			x.RO.Digests[j] = h
		}
		a = x.RO
	} else {
		in, e := verimask.BatchCHInput(x.Leaves[t.Slot], r.SID, r.Tau, r.Round, uint64(record*4+t.Slot))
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
	it.Proof = &verimask.Proof{Backend: "groth16", G: proof, Public: pub}
	return it
}
func name(slot int) string {
	if slot < 0 {
		return "ro"
	}
	return fmt.Sprintf("ch%d", slot)
}
func gate(path string) int64 {
	// The 100k GPU batch can finish CH well before RO. The coordinator's
	// case timeout owns cancellation; an early worker must retain its proofs.
	deadline := time.Now().Add(6 * time.Hour)
	for {
		b, e := os.ReadFile(path)
		if e == nil {
			var x map[string]int64
			must(json.Unmarshal(b, &x))
			target := x["start_unix_ns"]
			if left := time.Until(time.Unix(0, target)); left > 0 {
				time.Sleep(left)
			}
			return target
		}
		if time.Now().After(deadline) {
			panic("barrier timeout " + path)
		}
		time.Sleep(2 * time.Millisecond)
	}
}
func preloadWorker(sp spec, load func(int) prepared) (map[string]bool, map[int]prepared) {
	needed, inputs := map[string]bool{}, map[int]prepared{}
	for index, t := range sp.Tasks {
		if t.Slot == -2 {
			for j := 0; j < 4; j++ {
				needed[name(j)] = true
			}
			needed["ro"] = true
		} else {
			needed[name(t.Slot)] = true
		}
		if sp.SharedRO != nil && sp.GPU {
			if t.Slot != -1 {
				panic("shared GPU worker may only preload RO tasks")
			}
			// One record for warmup; all measured RO inputs are decoded after
			// claiming, so no worker replicates a static RO shard in memory.
			if index > 0 {
				continue
			}
		}
		if _, found := inputs[t.Record]; !found {
			inputs[t.Record] = load(t.Record)
		}
	}
	return needed, inputs
}

func worker(sel selection, setup, prep, out, planPath, specPath string) {
	failurePhase = "worker-input-load"
	load := time.Now()
	var p batchPlan
	read(planPath, &p)
	var sp spec
	read(specPath, &sp)
	if len(sp.Tasks) == 0 {
		panic("empty worker")
	}
	c, e := configuration(sel)
	must(e)
	sh, e := shapes(c)
	must(e)
	needed, inputs := preloadWorker(sp, func(record int) prepared { return loadInput(prep, record, sel) })
	var queue *roQueue
	if sp.SharedRO != nil {
		if sp.SharedRO.Records != p.count() || sp.SharedRO.Chunk < 1 || sp.SharedRO.Chunk > 32 ||
			(sp.GPU && sp.Role != "ro") || (!sp.GPU && sp.Role != "ch-ro") {
			panic("invalid shared RO worker specification")
		}
		needed["ro"] = true
		queue, e = openROQueue(out, planPath, p.count())
		must(e)
		defer queue.close()
	}
	failurePhase = "worker-key-load"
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
	failurePhase = "worker-warmup"
	for n, s := range suites {
		slot := -1
		if n != "ro" {
			slot = int(n[2] - '0')
		}
		t := task{sp.Tasks[0].Record, slot}
		it := generate(t, inputs[t.Record], c, p, s)
		must(s.Verify(it.Proof, it.Proof.Public))
	}
	runtime.GC()
	write(filepath.Join(out, fmt.Sprintf("ready-%03d.json", sp.ID)), map[string]any{"ready": true, "num_cpu": runtime.NumCPU(), "gomaxprocs": runtime.GOMAXPROCS(0), "load_and_warmup_ns": time.Since(load).Nanoseconds(), "warmups": len(suites), "preloaded_records": len(inputs)})
	failurePhase = "waiting-start"
	scheduled := gate(filepath.Join(out, sp.Gate))
	failurePhase = "proof-generation"
	start := time.Now().UnixNano()
	before := cpu()
	items := []item{}
	for _, t := range sp.Tasks {
		// GPU workers load only the warmup input, then load measured RO
		// work exclusively from the shared queue. CPU workers first finish CH.
		if queue != nil && t.Slot < 0 {
			continue
		}
		if t.Slot == -2 {
			for j := 0; j < 4; j++ {
				items = append(items, generate(task{t.Record, j}, inputs[t.Record], c, p, suites[name(j)]))
			}
			items = append(items, generate(task{t.Record, -1}, inputs[t.Record], c, p, suites["ro"]))
		} else {
			items = append(items, generate(t, inputs[t.Record], c, p, suites[name(t.Slot)]))
		}
	}
	chEnd := time.Now().UnixNano()
	var inputNS, claimNS int64
	sharedCount := 0
	if queue != nil {
		failurePhase = "shared-ro-generation"
		backend := "cpu"
		if sp.GPU {
			backend = "gpu"
		}
		for {
			beforeClaim := time.Now()
			first, end, err := queue.claim(sp.ID, backend, sp.SharedRO.Chunk)
			claimNS += time.Since(beforeClaim).Nanoseconds()
			must(err)
			if first == end {
				break
			}
			for record := first; record < end; record++ {
				x, found := inputs[record]
				if !found {
					beforeInput := time.Now()
					x = loadInput(prep, record, sel)
					inputNS += time.Since(beforeInput).Nanoseconds()
				}
				items = append(items, generate(task{record, -1}, x, c, p, suites["ro"]))
				sharedCount++
			}
		}
	}
	if activeGPU != nil {
		must(activeGPU.sync())
	}
	end := time.Now().UnixNano()
	used := cpu() - before
	stats := map[string]any{"complete": false, "id": sp.ID, "role": sp.Role, "num_cpu": runtime.NumCPU(), "gomaxprocs": runtime.GOMAXPROCS(0), "scheduled_start_unix_ns": scheduled, "generation_start_unix_ns": start, "generation_end_unix_ns": end, "generation_cpu_seconds": used, "items": items, "compile_calls": 0, "setup_calls": 0}
	if queue != nil {
		stats["shared_ro"] = map[string]any{"backend": map[bool]string{true: "gpu", false: "cpu"}[sp.GPU],
			"records": sharedCount, "ch_end_unix_ns": chEnd, "input_read_decode_ns": inputNS, "claim_ns": claimNS}
	}
	write(filepath.Join(out, fmt.Sprintf("generated-%03d.json", sp.ID)), map[string]any{"start": start, "end": end, "count": len(items)})
	failurePhase = "waiting-export"
	gate(filepath.Join(out, "EXPORT.json"))
	failurePhase = "verify-and-export"
	for i := range items {
		it := &items[i]
		s := suites[name(it.Slot)]
		must(s.Verify(it.Proof, it.Proof.Public))
		id := fmt.Sprintf("ch-%06d", it.Record*4+it.Slot)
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
func verify(sel selection, setup, prep, out, planPath string, verificationWorkers int) {
	if verificationWorkers < 1 || verificationWorkers > 96 {
		panic("verify-workers must be in 1..96")
	}
	var p batchPlan
	read(planPath, &p)
	c, e := configuration(sel)
	must(e)
	sh, e := shapes(c)
	must(e)
	var trusted verimask.RoundReceiverConfig
	read(filepath.Join(setup, "trusted/keys.json"), &trusted)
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
			if it.Record < 0 || it.Record >= p.count() || it.Slot < -1 || it.Slot > 3 {
				panic("unexpected task")
			}
			index[key] = it
		}
	}
	if len(index) != p.count()*5 {
		panic("proof coverage mismatch")
	}
	workerCount := min(p.count(), verificationWorkers)
	workerNegatives := make([]map[string]bool, workerCount)
	workerRecords := make([]int, workerCount)
	started := time.Now()
	beforeCPU := cpu()
	must(runRecordWorkers(p.count(), verificationWorkers, func(worker int) func(int) {
		vs := map[string]*verimask.PublicVerifier{}
		for j := 0; j < 4; j++ {
			v, e := verimask.LoadPublicVerifier(filepath.Join(setup, "trusted", name(j)), sh[name(j)], trusted.CH[j])
			must(e)
			vs[name(j)] = v
		}
		roVerifier, err := verimask.LoadPublicVerifier(filepath.Join(setup, "trusted/ro"), sh["ro"], trusted.RO)
		must(err)
		vs["ro"] = roVerifier
		negative := map[string]bool{}
		workerNegatives[worker] = negative
		return func(r int) {
			request, localRecord := p.requestForRecord(r)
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
				expected, e := verimask.Hash(verimask.TagSessionDigest, l.Hash, request.Tau)
				must(e)
				if val(rc.Digests[j]).Cmp(expected) != 0 {
					panic("RO/source mismatch")
				}
			}
			for j := range c.Roots {
				rc.Roots[j] = pub[1+len(rc.Digests)+j]
			}
			for j := 0; j < 4; j++ {
				it, ok := index[fmt.Sprintf("%d/%d", r, j)]
				if !ok {
					panic("missing CH")
				}
				cp, e := vs[name(j)].LoadProof(filepath.Join(out, it.Directory), it.Files)
				must(e)
				cc, e := cp.CHPublic(c.CH[j])
				must(e)
				must(verimask.CheckRequest(cc, rc, j, c.CH[j], c.Params[j], c.RO, c.Roots, request.SID, request.Tau, request.Round, uint64(localRecord*4+j)))
				expected, e := verimask.MaskOutput(c.CH[j], c.Params[j], x.Leaves[j].Value)
				must(e)
				if !reflect.DeepEqual(expected, it.Output) {
					panic("delivery/source mismatch")
				}
				in := verimask.CHInput{SID: request.SID, Round: request.Round, ObjectIndex: uint64(localRecord*4 + j), Opening: it.Opening}
				commit, e := verimask.OutputCommitment(c.CH[j], in, it.Output)
				must(e)
				if commit.Cmp(val(cc.Commitment)) != 0 {
					panic("opening mismatch")
				}
				if r == 0 && j == 0 {
					if verimask.CheckRequest(cc, rc, j, c.CH[j], c.Params[j], c.RO, c.Roots, request.SID, request.Tau, request.Round+1, 0) == nil {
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
					if verimask.CheckRequest(cc, rc, j, c.CH[j], c.Params[j], c.RO, altered, request.SID, request.Tau, request.Round, 0) == nil {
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
				if j == 0 && (r == 1 || r == requestRecords) {
					first := index["0/0"]
					other, e := vs[name(j)].LoadProof(filepath.Join(out, first.Directory), first.Files)
					must(e)
					otherPublic, e := other.CHPublic(c.CH[j])
					must(e)
					if verimask.CheckRequest(otherPublic, rc, j, c.CH[j], c.Params[j], c.RO, c.Roots, request.SID, request.Tau, request.Round, uint64(localRecord*4+j)) == nil {
						panic("proof from another record or request accepted")
					}
					if r == 1 {
						negative["cross_record"] = true
					} else {
						negative["cross_request"] = true
					}
				}
			}
			workerRecords[worker]++
		}
	}))
	negative := map[string]bool{}
	for _, checks := range workerNegatives {
		for name, passed := range checks {
			negative[name] = passed
		}
	}
	for _, name := range []string{"wrong_round", "wrong_opening", "wrong_roots", "invalid_proof"} {
		if !negative[name] {
			panic("missing negative check: " + name)
		}
	}
	if p.count() > 1 && !negative["cross_record"] {
		panic("missing cross-record check")
	}
	if p.count() > requestRecords && !negative["cross_request"] {
		panic("missing cross-request check")
	}
	checked := 0
	for _, count := range workerRecords {
		checked += count
	}
	if checked != p.count() {
		panic(fmt.Sprintf("verification worker coverage %d != records %d", checked, p.count()))
	}
	fmt.Printf("verified %d records / %d proofs with %d record workers in %.6f seconds (CPU %.6f seconds)\n", p.count(), p.count()*5, workerCount, time.Since(started).Seconds(), cpu()-beforeCPU)

	write(filepath.Join(out, "verification.json"), map[string]any{"complete": true, "records": p.count(), "ch": p.count() * 4, "ro": p.count(), "independent_vk_only": true, "request_link_source_output_opening_checks": true, "negative_checks": negative, "record_workers": workerCount, "worker_records": workerRecords, "gomaxprocs": runtime.GOMAXPROCS(0), "verification_cpu_seconds": cpu() - beforeCPU, "parallel_record_wall_seconds": time.Since(started).Seconds()})
}
func main() {
	logger.Disable()
	gob.Register(&big.Int{})
	mode := flag.String("mode", "worker", "setup,prepare,plan,check-inputs,init-ro-queue,worker,verify,verify-ro")
	selectionPath := flag.String("selection", "", "frozen selection")
	setup := flag.String("setup", "", "matching keys")
	prep := flag.String("prepared", "", "prepared leaves")
	out := flag.String("out", "", "run output")
	planPath := flag.String("plan", "", "shared subset plan")
	specPath := flag.String("spec", "", "worker task specification")
	count := flag.Int("records", 64, "records in a single subset")
	verificationWorkers := flag.Int("verify-workers", 48, "independent record verification workers, 1..96")
	prepareJobs := flag.Int("prepare-jobs", 1, "concurrent dataset preparation, 1..16")
	resumePrepared := flag.Bool("resume-prepared", false, "validate complete prepared groups before reuse")
	flag.Parse()
	failurePhase = *mode
	defer func() {
		if cause := recover(); cause != nil {
			reportFailure(cause, *mode, *out)
			os.Exit(1)
		}
	}()
	var sel selection
	read(*selectionPath, &sel)
	if *mode != "plan" && *mode != "check-inputs" && *mode != "setup" && *mode != "prepare" {
		var p batchPlan
		read(*planPath, &p)
		must(p.validate(len(sel.Records)))
		b, e := os.ReadFile(*selectionPath)
		must(e)
		h := sha256.Sum256(b)
		if p.SelectionSHA != hex.EncodeToString(h[:]) {
			panic("plan selection SHA-256 mismatch")
		}
	}
	switch *mode {
	case "setup":
		setupFields(sel, *out)
	case "prepare":
		must(prepare(sel, *out, *prepareJobs, *resumePrepared))
	case "init-ro-queue":
		var p batchPlan
		read(*planPath, &p)
		if p.count() != *count {
			panic("queue count differs from plan")
		}
		must(initializeROQueue(*out, *planPath, *count))
	case "check-inputs":
		c, e := configuration(sel)
		must(e)
		for i := range sel.Records {
			x := loadInput(*prep, i, sel)
			if len(x.Leaves) != len(c.CH) || x.RO == nil {
				panic("prepared input shape differs")
			}
		}
		write(filepath.Join(*out, "input-check.json"), map[string]any{"complete": true, "records": len(sel.Records), "proofs_generated": 0, "scope": "decode all prepared records and check their embedded source selection and object counts"})
	case "plan":
		c, e := configuration(sel)
		must(e)
		if *count < 1 || *count > len(sel.Records) {
			panic("invalid records")
		}
		r := verimask.RoundRequest{Round: 1, CH: c.CH, Parameters: c.Params, RO: c.RO, Roots: c.Roots, PaymentAlgorithm: payment.Keccak256, PaymentAnchor: big.NewInt(1)}
		b, e := os.ReadFile(*selectionPath)
		must(e)
		h := sha256.Sum256(b)
		if _, e = os.Stat(*planPath); !os.IsNotExist(e) {
			panic("plan exists")
		}
		p, e := newBatchPlan(r, *count, hex.EncodeToString(h[:]))
		must(e)
		write(*planPath, p)
	case "worker":
		worker(sel, *setup, *prep, *out, *planPath, *specPath)
	case "verify":
		verify(sel, *setup, *prep, *out, *planPath, *verificationWorkers)
	case "verify-ro":
		verifyROCalibration(sel, *setup, *prep, *out, *planPath, *verificationWorkers)
	default:
		panic("unknown mode")
	}
}
