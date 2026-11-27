// Cached CH/RO benchmark; every measured proof is verified.
// prepare is the only mode allowed to compile or run Setup; run only reads files.
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/big"
	"math/rand"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark-crypto/ecc/bn254/fr"
	"github.com/consensys/gnark/backend/groth16"
	"github.com/consensys/gnark/backend/plonk"
	"github.com/consensys/gnark/backend/witness"
	"github.com/consensys/gnark/constraint"
	"github.com/consensys/gnark/frontend"
	"github.com/consensys/gnark/frontend/cs/r1cs"
	"github.com/consensys/gnark/frontend/cs/scs"
	gnarklog "github.com/consensys/gnark/logger"
	"github.com/consensys/gnark/test/unsafekzg"
	verimask "github.com/ustcoliver/verimask/circuits"
)

var roDepths = []int{7, 20}
var onlyRO, onlyCH bool

func names() []string {
	n := []string{}
	if !onlyRO {
		n = append(n, "range", "subset", "substr")
	}
	for _, d := range roDepths {
		if onlyCH {
			break
		}
		n = append(n, fmt.Sprintf("ro%d", d))
	}
	return n
}

func expectedIDs() map[string]bool {
	ids := map[string]bool{}
	for _, backend := range []string{"groth16", "plonk"} {
		for _, name := range names() {
			ids[backend+"_new_"+name] = true
		}
	}
	return ids
}

type fixture struct {
	Name        string
	Shape       frontend.Circuit
	Assignments []frontend.Circuit
	Expected    map[string]int
}
type artifact struct {
	Bytes  int64  `json:"bytes"`
	SHA256 string `json:"sha256"`
}
type metadata struct {
	ID          string              `json:"id"`
	Source      string              `json:"source_id"`
	Backend     string              `json:"backend"`
	Constraints int                 `json:"constraints"`
	CompileNS   int64               `json:"compile_ns"`
	SetupNS     int64               `json:"setup_ns"`
	Files       map[string]artifact `json:"files"`
	Witnesses   int                 `json:"witnesses"`
}
type suite struct {
	Meta         metadata
	CS           constraint.ConstraintSystem
	GPK          groth16.ProvingKey
	GVK          groth16.VerifyingKey
	PPK          plonk.ProvingKey
	PVK          plonk.VerifyingKey
	Full, Public []witness.Witness
}
type sample struct {
	ID       string `json:"id"`
	Block    int    `json:"block"`
	Round    int    `json:"round"`
	Order    int    `json:"order"`
	Witness  int    `json:"witness"`
	ProveNS  int64  `json:"prove_ns"`
	VerifyNS int64  `json:"verify_ns"`
	GCBefore uint32 `json:"gc_before"`
	GCAfter  uint32 `json:"gc_after"`
}
type result struct {
	Source                 string `json:"source_id"`
	Complete               bool   `json:"complete"`
	SetupCalls             int    `json:"setup_calls"`
	CompileCalls           int    `json:"compile_calls"`
	Started                string `json:"started_utc"`
	Completed              string `json:"completed_utc"`
	Go                     string `json:"go"`
	GOMAXPROCS             int    `json:"gomaxprocs"`
	Blocks, Rounds, Warmup int
	LoadNS                 int64      `json:"load_ns"`
	Circuits               []metadata `json:"circuits"`
	Samples                []sample   `json:"samples"`
}

func check(err error) {
	if err != nil {
		panic(err)
	}
}
func jsonFile(path string, v any) {
	b, e := json.MarshalIndent(v, "", "  ")
	check(e)
	check(os.WriteFile(path, append(b, '\n'), 0600))
}
func fingerprint(path string) artifact {
	b, e := os.ReadFile(path)
	check(e)
	h := sha256.Sum256(b)
	return artifact{int64(len(b)), hex.EncodeToString(h[:])}
}
func save(path string, v io.WriterTo) artifact {
	f, e := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	check(e)
	_, e = v.WriteTo(f)
	check(e)
	check(f.Close())
	return fingerprint(path)
}
func read(path string, v io.ReaderFrom) {
	f, e := os.Open(path)
	check(e)
	defer f.Close()
	n, e := v.ReadFrom(f)
	check(e)
	st, e := f.Stat()
	check(e)
	if n != st.Size() {
		panic("trailing serialized bytes")
	}
}
func fixtures() []fixture {
	selected := []fixture{}
	schema, data, configs, params, _ := verimask.SmokeFixture()
	batch, e := verimask.BuildBatch(schema, data)
	check(e)
	for _, item := range []struct {
		Name        string
		Index, G, P int
	}{{"range", 0, 2501, 4464}, {"subset", 2, 2047, 3570}, {"substr", 1, 2119, 3649}} {
		if onlyRO {
			continue
		}
		shape, e := verimask.NewCH(configs[item.Index])
		check(e)
		f := fixture{Name: "new_" + item.Name, Shape: shape, Expected: map[string]int{"groth16": item.G, "plonk": item.P}}
		for j := 0; j < 8; j++ {
			leaf, e := batch.Leaf(0, j%2, configs[item.Index].Object)
			check(e)
			in, e := verimask.BatchCHInput(leaf, verimask.Int(123), verimask.Int(456), 1, uint64(j))
			check(e)
			a, _, e := verimask.AssignCH(configs[item.Index], params[item.Index], in)
			check(e)
			f.Assignments = append(f.Assignments, a)
		}
		selected = append(selected, f)
	}
	for _, d := range roDepths {
		if onlyCH {
			break
		}
		schema, data, _, _, cfg := verimask.SmokeFixture()
		schema.Config.DMax = d
		cfg.IMT = schema.Config
		batch, e := verimask.BuildBatch(schema, data)
		check(e)
		shape, e := verimask.NewRO(cfg)
		check(e)
		g, p := 0, 0
		if d == 7 {
			g, p = 5887, 9538
		}
		if d == 20 {
			g, p = 10762, 17429
		}
		f := fixture{Name: fmt.Sprintf("new_ro%d", d), Shape: shape, Expected: map[string]int{"groth16": g, "plonk": p}}
		for j := 0; j < 8; j++ {
			a, e := verimask.AssignRO(cfg, batch, 0, j%2, verimask.Int(456), []*big.Int{verimask.Int(9), batch.Root, verimask.Int(10)}, 1)
			check(e)
			f.Assignments = append(f.Assignments, a)
		}
		selected = append(selected, f)
	}
	return selected
}

func prepare(cache, source string) {
	// Refuse to replace any setup material, even if preparation was interrupted.
	if _, e := os.Stat(cache); !os.IsNotExist(e) {
		panic("cache already exists: never overwrite setup")
	}
	check(os.MkdirAll(cache, 0700))
	for _, f := range fixtures() {
		for _, backend := range []string{"groth16", "plonk"} {
			m := metadata{ID: backend + "_" + f.Name, Source: source, Backend: backend, Files: map[string]artifact{}, Witnesses: len(f.Assignments)}
			dir := filepath.Join(cache, m.ID)
			check(os.Mkdir(dir, 0700))
			var cs constraint.ConstraintSystem
			var e error
			start := time.Now()
			if backend == "groth16" {
				cs, e = frontend.Compile(ecc.BN254.ScalarField(), r1cs.NewBuilder, f.Shape)
			} else {
				cs, e = frontend.Compile(ecc.BN254.ScalarField(), scs.NewBuilder, f.Shape)
			}
			m.CompileNS = time.Since(start).Nanoseconds()
			check(e)
			m.Constraints = cs.GetNbConstraints()
			if want := f.Expected[backend]; want != 0 && m.Constraints != want {
				panic(fmt.Sprintf("unexpected constraints %s: %d", m.ID, m.Constraints))
			}
			var pk, vk io.WriterTo
			start = time.Now()
			if backend == "groth16" {
				a, b, e := groth16.Setup(cs)
				check(e)
				pk, vk = a, b
			} else {
				sr, lag, e := unsafekzg.NewSRS(cs)
				check(e)
				a, b, e := plonk.Setup(cs, sr, lag)
				check(e)
				pk, vk = a, b
			}
			m.SetupNS = time.Since(start).Nanoseconds()
			m.Files["ccs.bin"] = save(filepath.Join(dir, "ccs.bin"), cs)
			m.Files["pk.bin"] = save(filepath.Join(dir, "pk.bin"), pk)
			m.Files["vk.bin"] = save(filepath.Join(dir, "vk.bin"), vk)
			for i, a := range f.Assignments {
				w, e := frontend.NewWitness(a, ecc.BN254.ScalarField())
				check(e)
				pub, e := w.Public()
				check(e)
				for name, obj := range map[string]io.WriterTo{fmt.Sprintf("witness%d.bin", i): w, fmt.Sprintf("public%d.bin", i): pub} {
					m.Files[name] = save(filepath.Join(dir, name), obj)
				}
			}
			jsonFile(filepath.Join(dir, "metadata.json"), m)
			fmt.Println("Prepared", m.ID, m.Constraints)
		}
	}
	jsonFile(filepath.Join(cache, "complete.json"), map[string]any{"source_id": source, "setup_calls": len(expectedIDs()), "compile_calls": len(expectedIDs()), "complete": true})
}
func load(cache, source string) []*suite {
	var ready struct {
		Source   string `json:"source_id"`
		Complete bool   `json:"complete"`
	}
	b, e := os.ReadFile(filepath.Join(cache, "complete.json"))
	check(e)
	check(json.Unmarshal(b, &ready))
	if !ready.Complete || ready.Source != source {
		panic("incomplete or incompatible setup cache")
	}
	entries, e := os.ReadDir(cache)
	check(e)
	var suites []*suite
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		dir := filepath.Join(cache, entry.Name())
		s := &suite{}
		b, e := os.ReadFile(filepath.Join(dir, "metadata.json"))
		check(e)
		check(json.Unmarshal(b, &s.Meta))
		m := s.Meta
		if m.Source != source || m.ID != entry.Name() {
			panic("setup source mismatch")
		}
		for name, want := range m.Files {
			if fingerprint(filepath.Join(dir, name)) != want {
				panic("cache digest mismatch: " + name)
			}
		}
		if m.Backend == "groth16" {
			s.CS = groth16.NewCS(ecc.BN254)
			s.GPK = groth16.NewProvingKey(ecc.BN254)
			s.GVK = groth16.NewVerifyingKey(ecc.BN254)
			read(filepath.Join(dir, "pk.bin"), s.GPK)
			read(filepath.Join(dir, "vk.bin"), s.GVK)
		} else if m.Backend == "plonk" {
			s.CS = plonk.NewCS(ecc.BN254)
			s.PPK = plonk.NewProvingKey(ecc.BN254)
			s.PVK = plonk.NewVerifyingKey(ecc.BN254)
			read(filepath.Join(dir, "pk.bin"), s.PPK)
			read(filepath.Join(dir, "vk.bin"), s.PVK)
		} else {
			panic("unknown cached backend")
		}
		read(filepath.Join(dir, "ccs.bin"), s.CS)
		if s.CS.GetNbConstraints() != m.Constraints {
			panic("cached constraints mismatch")
		}
		for i := 0; i < m.Witnesses; i++ {
			w, e := witness.New(ecc.BN254.ScalarField())
			check(e)
			p, e := witness.New(ecc.BN254.ScalarField())
			check(e)
			read(filepath.Join(dir, fmt.Sprintf("witness%d.bin", i)), w)
			read(filepath.Join(dir, fmt.Sprintf("public%d.bin", i)), p)
			actual, e := w.Public()
			check(e)
			ab, e := actual.MarshalBinary()
			check(e)
			pb, e := p.MarshalBinary()
			check(e)
			if string(ab) != string(pb) {
				panic("full/public witness mismatch")
			}
			s.Full = append(s.Full, w)
			s.Public = append(s.Public, p)
		}
		suites = append(suites, s)
	}
	ids := expectedIDs()
	for _, s := range suites {
		if !ids[s.Meta.ID] {
			panic("unexpected cached circuit: " + s.Meta.ID)
		}
		delete(ids, s.Meta.ID)
	}
	if len(ids) != 0 {
		panic("missing cached circuits")
	}
	return suites
}
func prove(s *suite, index int) (io.WriterTo, int64, int64) {
	var proof io.WriterTo
	var e error
	start := time.Now()
	if s.Meta.Backend == "groth16" {
		proof, e = groth16.Prove(s.CS, s.GPK, s.Full[index])
	} else {
		proof, e = plonk.Prove(s.CS, s.PPK, s.Full[index])
	}
	elapsed := time.Since(start).Nanoseconds()
	check(e)
	start = time.Now()
	if s.Meta.Backend == "groth16" {
		e = groth16.Verify(proof.(groth16.Proof), s.GVK, s.Public[index])
	} else {
		e = plonk.Verify(proof.(plonk.Proof), s.PVK, s.Public[index])
	}
	verify := time.Since(start).Nanoseconds()
	check(e)
	return proof, elapsed, verify
}
func run(cache, output, source string, blocks, rounds, warmup int) {
	check(os.Mkdir(output, 0700))
	r := result{Source: source, Started: time.Now().UTC().Format(time.RFC3339), Go: runtime.Version(), GOMAXPROCS: runtime.GOMAXPROCS(0), Blocks: blocks, Rounds: rounds, Warmup: warmup}
	start := time.Now()
	suites := load(cache, source)
	r.LoadNS = time.Since(start).Nanoseconds()
	for _, s := range suites {
		r.Circuits = append(r.Circuits, s.Meta)
	}
	// Shuffle circuit order with a fixed seed; retain every sample.
	byID := map[string]*suite{}
	for _, s := range suites {
		byID[s.Meta.ID] = s
	}
	var pairs [][]*suite
	for _, backend := range []string{"groth16", "plonk"} {
		for _, name := range names() {
			group := []*suite{byID[backend+"_new_"+name]}
			pairs = append(pairs, group)
		}
	}
	rng := rand.New(rand.NewSource(20261011))
	order := 0
	for block := 0; block < blocks; block++ {
		for _, s := range suites {
			for j := 0; j < warmup; j++ {
				proof, _, _ := prove(s, j%len(s.Full))
				if block == 0 && j == 0 {
					save(filepath.Join(output, s.Meta.ID+"-warmup-proof.bin"), proof)
					// Verify that the cached VK also rejects an altered public vector.
					v := s.Public[0].Vector().(fr.Vector)
					original := v[0]
					v[0].Add(&original, new(fr.Element).SetOne())
					var e error
					if s.Meta.Backend == "groth16" {
						e = groth16.Verify(proof.(groth16.Proof), s.GVK, s.Public[0])
					} else {
						e = plonk.Verify(proof.(plonk.Proof), s.PVK, s.Public[0])
					}
					v[0] = original
					if e == nil {
						panic("tampered public input accepted")
					}
				}
			}
		}
		for round := 0; round < rounds; round++ {
			rng.Shuffle(len(pairs), func(i, j int) { pairs[i], pairs[j] = pairs[j], pairs[i] })
			for _, pair := range pairs {
				if len(pair) == 2 && (round+block)%2 == 1 {
					pair[0], pair[1] = pair[1], pair[0]
				}
				for _, s := range pair {
					index := (block*rounds + round) % len(s.Full)
					var before, after runtime.MemStats
					runtime.ReadMemStats(&before)
					proof, pns, vns := prove(s, index)
					runtime.ReadMemStats(&after)
					r.Samples = append(r.Samples, sample{s.Meta.ID, block, round, order, index, pns, vns, before.NumGC, after.NumGC})
					order++
					if block == blocks-1 && round == rounds-1 {
						save(filepath.Join(output, s.Meta.ID+"-last-proof.bin"), proof)
					}
				}
			}
		}
		jsonFile(filepath.Join(output, "result.json"), r)
		fmt.Println("Completed block", block+1, "samples", len(r.Samples))
	}
	r.Complete = true
	r.Completed = time.Now().UTC().Format(time.RFC3339)
	jsonFile(filepath.Join(output, "result.json"), r)
}
func main() {
	mode := flag.String("mode", "run", "prepare or run")
	cache := flag.String("cache", "", "fixed setup directory")
	output := flag.String("output", "", "new measurement directory")
	source := flag.String("source-id", "", "source/config hash")
	blocks := flag.Int("blocks", 3, "measurement blocks")
	rounds := flag.Int("rounds", 20, "samples per block and circuit")
	warmup := flag.Int("warmup", 3, "unmeasured proofs per block and circuit")
	depths := flag.String("ro-depths", "10,12,14,16,18,20", "distinct maximum IMT depths, comma separated")
	flag.BoolVar(&onlyRO, "only-ro", false, "measure root obfuscation only")
	flag.BoolVar(&onlyCH, "only-ch", false, "measure range, subset and string CH only")
	flag.Parse()
	if onlyRO && onlyCH {
		panic("only-ro and only-ch are mutually exclusive")
	}
	roDepths = nil
	seen := map[int]bool{}
	for _, part := range strings.Split(*depths, ",") {
		d, err := strconv.Atoi(strings.TrimSpace(part))
		if err != nil || d < 7 || d > 30 || seen[d] {
			panic("invalid or duplicate RO depth; require distinct depths 7..30")
		}
		seen[d] = true
		roDepths = append(roDepths, d)
	}
	if *cache == "" || *source == "" || *blocks < 1 || *rounds < 2 || *rounds%2 != 0 || *warmup < 1 {
		panic("invalid benchmark options")
	}
	gnarklog.Disable()
	if *mode == "prepare" {
		prepare(*cache, *source)
	} else if *mode == "run" {
		if *output == "" {
			panic("output required")
		}
		run(*cache, *output, *source, *blocks, *rounds, *warmup)
	} else {
		panic("invalid mode")
	}
}
