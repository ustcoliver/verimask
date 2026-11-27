// verimask-ved imports the entire frozen VED release and builds actual monthly
// IMTs with private per-vehicle state. No Compile/Setup occurs in this command.
package main

import (
	"bufio"
	"crypto/sha256"
	"encoding/binary"
	"encoding/csv"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"io"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"
)

type sourceFile struct {
	Path   string `json:"path"`
	Bytes  int64  `json:"bytes"`
	SHA256 string `json:"sha256"`
}
type control struct {
	Version         int                       `json:"version"`
	Schema          verimask.Schema           `json:"schema"`
	Columns         []string                  `json:"columns"`
	Places          []int                     `json:"places"`
	ExpectedMissing []int64                   `json:"expected_missing"`
	Months          map[string]map[string]int `json:"months"`
	Vehicles        map[string][]string       `json:"vehicles"`
	Files           []sourceFile              `json:"files"`
	ExpectedRows    int                       `json:"expected_rows"`
}
type partition struct {
	ID         uint64            `json:"id"`
	Month      string            `json:"month"`
	Vehicle    uint64            `json:"vehicle"`
	Rows       int               `json:"rows"`
	File       string            `json:"file"`
	Data       verimask.Artifact `json:"data"`
	Attributes []string          `json:"attributes"`
}
type inputIndex struct {
	Complete     bool            `json:"complete"`
	Version      int             `json:"version"`
	ControlSHA   string          `json:"control_sha256"`
	Rows         int             `json:"rows"`
	Schema       verimask.Schema `json:"schema"`
	Parts        []partition     `json:"partitions"`
	Missing      []int64         `json:"missing"`
	Files        []sourceFile    `json:"files"`
	WallNS       int64           `json:"wall_ns"`
	ParseWriteNS int64           `json:"parse_and_write_ns"`
	HashPartsNS  int64           `json:"partition_hash_ns"`
}

func artifact(path string) (verimask.Artifact, error) {
	f, e := os.Open(path)
	if e != nil {
		return verimask.Artifact{}, e
	}
	defer f.Close()
	h := sha256.New()
	n, e := io.Copy(h, f)
	return verimask.Artifact{Bytes: n, SHA256: hex.EncodeToString(h.Sum(nil))}, e
}
func readJSON(path string, value any) error {
	r, e := os.ReadFile(path)
	if e != nil {
		return e
	}
	return json.Unmarshal(r, value)
}
func writeJSON(path string, value any) error {
	r, e := json.MarshalIndent(value, "", "  ")
	if e != nil {
		return e
	}
	return os.WriteFile(path, append(r, '\n'), 0600)
}
func readControl(path string) (control, string, error) {
	var c control
	if e := readJSON(path, &c); e != nil {
		return c, "", e
	}
	if c.Version != 1 || len(c.Columns) != 22 || len(c.Places) != 22 || len(c.Files) != 54 || len(c.Months) != 13 || c.ExpectedRows != 22436808 {
		return c, "", fmt.Errorf("not the frozen complete VED control")
	}
	if e := c.Schema.Validate(); e != nil {
		return c, "", e
	}
	a, e := artifact(path)
	return c, a.SHA256, e
}

// Exact decimal-to-fixed-point conversion, with no float64 intermediate.
func fixed(raw string, places int) (int64, error) {
	s := strings.TrimSpace(raw)
	switch strings.ToUpper(s) {
	case "", "NAN", "NA", "N/A", "NULL", "NONE", "NO DATA":
		return math.MinInt64, nil
	}
	negative := false
	if len(s) > 0 && (s[0] == '-' || s[0] == '+') {
		negative = s[0] == '-'
		s = s[1:]
	}
	exponent := 0
	if p := strings.IndexAny(s, "eE"); p >= 0 {
		var e error
		exponent, e = strconv.Atoi(s[p+1:])
		if e != nil || exponent < -10000 || exponent > 10000 {
			return 0, fmt.Errorf("invalid exponent")
		}
		s = s[:p]
	}
	var digits strings.Builder
	fraction := 0
	dot := false
	for i := 0; i < len(s); i++ {
		if s[i] == '.' && !dot {
			dot = true
			continue
		}
		if s[i] < '0' || s[i] > '9' {
			return 0, fmt.Errorf("invalid decimal")
		}
		digits.WriteByte(s[i])
		if dot {
			fraction++
		}
	}
	d := digits.String()
	if len(d) == 0 {
		return 0, fmt.Errorf("empty decimal")
	}
	if strings.Trim(d, "0") == "" {
		return 0, nil
	}
	shift := places + exponent - fraction
	for shift < 0 {
		if len(d) == 0 || d[len(d)-1] != '0' {
			return 0, fmt.Errorf("precision exceeds frozen scale")
		}
		d = d[:len(d)-1]
		shift++
	}
	d = strings.TrimLeft(d, "0")
	if d == "" {
		return 0, nil
	}
	v, e := strconv.ParseUint(d, 10, 64)
	if e != nil || v > math.MaxInt64 {
		return 0, fmt.Errorf("integer overflow/missing collision")
	}
	if shift > 19 {
		return 0, fmt.Errorf("fixed point overflow")
	}
	for i := 0; i < shift; i++ {
		if v > math.MaxInt64/10 {
			return 0, fmt.Errorf("fixed point overflow")
		}
		v *= 10
	}
	if negative {
		return -int64(v), nil
	}
	return int64(v), nil
}

type partWriter struct {
	f    *os.File
	w    *bufio.Writer
	used uint64
}

func importAll(controlPath, source, out string) error {
	start := time.Now()
	c, pin, e := readControl(controlPath)
	if e != nil {
		return e
	}
	if e = os.Mkdir(filepath.Join(out, "parts"), 0700); e != nil {
		return e
	}
	idx := inputIndex{Version: 1, ControlSHA: pin, Schema: c.Schema, Missing: make([]int64, 22)}
	parts := map[uint64]*partition{}
	writers := map[uint64]*partWriter{}
	var tick uint64
	closeWriter := func(id uint64) error {
		w := writers[id]
		if e := w.w.Flush(); e != nil {
			return e
		}
		if e := w.f.Close(); e != nil {
			return e
		}
		delete(writers, id)
		return nil
	}
	defer func() {
		for _, w := range writers {
			w.w.Flush()
			w.f.Close()
		}
	}()
	openWriter := func(id uint64) (*partWriter, error) {
		tick++
		if w, ok := writers[id]; ok {
			w.used = tick
			return w, nil
		}
		if len(writers) >= 64 {
			var oldest uint64
			first := true
			for k, w := range writers {
				if first || w.used < writers[oldest].used {
					oldest = k
					first = false
				}
			}
			if e := closeWriter(oldest); e != nil {
				return nil, e
			}
		}
		name := filepath.Join(out, parts[id].File)
		f, e := os.OpenFile(name, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if e != nil {
			return nil, e
		}
		w := &partWriter{f, bufio.NewWriterSize(f, 65536), tick}
		writers[id] = w
		return w, nil
	}
	parseStart := time.Now()
	for ordinal, file := range c.Files {
		if !filepath.IsLocal(file.Path) {
			return fmt.Errorf("source path")
		}
		f, e := os.Open(filepath.Join(source, file.Path))
		if e != nil {
			return e
		}
		h := sha256.New()
		r := csv.NewReader(io.TeeReader(f, h))
		r.ReuseRecord = true
		header, e := r.Read()
		if e != nil {
			f.Close()
			return e
		}
		header[0] = strings.TrimPrefix(header[0], "\ufeff")
		if len(header) != 22 {
			f.Close()
			return fmt.Errorf("header width")
		}
		for j := range header {
			if header[j] != c.Columns[j] {
				f.Close()
				return fmt.Errorf("header differs")
			}
		}
		rows := 0
		for {
			raw, e := r.Read()
			if e == io.EOF {
				break
			}
			if e != nil {
				f.Close()
				return fmt.Errorf("%s: %w", file.Path, e)
			}
			line, _ := r.FieldPos(0)
			if line >= 1000000000 {
				return fmt.Errorf("row ID overflow")
			}
			var values [22]int64
			for j, s := range raw {
				values[j], e = fixed(s, c.Places[j])
				if e != nil {
					f.Close()
					return fmt.Errorf("%s:%d column %d: %w", file.Path, line, j, e)
				}
				if values[j] == math.MinInt64 {
					idx.Missing[j]++
				}
			}
			if values[0] <= 0 || values[1] <= 0 {
				f.Close()
				return fmt.Errorf("missing day/vehicle")
			}
			day := values[0]
			for j := 0; j < c.Places[0]; j++ {
				day /= 10
			}
			date := time.Date(2017, 11, 1, 0, 0, 0, 0, time.UTC).AddDate(0, 0, int(day)-1)
			month := date.Format("2006-01")
			monthIndex := (date.Year()-2017)*12 + int(date.Month()) - 11
			vehicle := uint64(values[1])
			key := strconv.FormatUint(vehicle, 10)
			expected, ok := c.Months[month][key]
			attrs, known := c.Vehicles[key]
			if !ok || !known || monthIndex < 0 || monthIndex > 12 || vehicle >= 1<<32 {
				f.Close()
				return fmt.Errorf("unknown source month/vehicle")
			}
			id := uint64(monthIndex)<<32 | vehicle
			if _, ok := parts[id]; !ok {
				parts[id] = &partition{ID: id, Month: month, Vehicle: vehicle, File: fmt.Sprintf("parts/%012d.bin", id), Attributes: attrs}
			}
			part := parts[id]
			part.Rows++
			if part.Rows > expected {
				f.Close()
				return fmt.Errorf("source partition exceeds audit")
			}
			w, e := openWriter(id)
			if e != nil {
				f.Close()
				return e
			}
			var encoded [184]byte
			binary.BigEndian.PutUint64(encoded[:8], uint64(ordinal)*1000000000+uint64(line))
			for j, v := range values {
				binary.BigEndian.PutUint64(encoded[8+j*8:16+j*8], uint64(v))
			}
			if _, e = w.w.Write(encoded[:]); e != nil {
				f.Close()
				return e
			}
			idx.Rows++
			rows++
		}
		if e = f.Close(); e != nil {
			return e
		}
		info, e := os.Stat(filepath.Join(source, file.Path))
		if e != nil {
			return e
		}
		if info.Size() != file.Bytes || hex.EncodeToString(h.Sum(nil)) != file.SHA256 {
			return fmt.Errorf("source digest differs: %s", file.Path)
		}
		idx.Files = append(idx.Files, file)
		if e = writeJSON(filepath.Join(out, "progress.json"), map[string]any{"files": ordinal + 1, "rows": idx.Rows}); e != nil {
			return e
		}
		fmt.Printf("Imported %d/54: %s (%d rows), total %d\n", ordinal+1, file.Path, rows, idx.Rows)
	}
	for id := range writers {
		if e = closeWriter(id); e != nil {
			return e
		}
	}
	idx.ParseWriteNS = time.Since(parseStart).Nanoseconds()
	hashStart := time.Now()
	for _, p := range parts {
		if p.Rows != c.Months[p.Month][strconv.FormatUint(p.Vehicle, 10)] {
			return fmt.Errorf("partition count mismatch")
		}
		p.Data, e = artifact(filepath.Join(out, p.File))
		if e != nil {
			return e
		}
		if p.Data.Bytes != int64(p.Rows)*184 {
			return fmt.Errorf("binary record width")
		}
		idx.Parts = append(idx.Parts, *p)
	}
	sort.Slice(idx.Parts, func(i, j int) bool { return idx.Parts[i].ID < idx.Parts[j].ID })
	expectedParts := 0
	for _, m := range c.Months {
		expectedParts += len(m)
	}
	if idx.Rows != c.ExpectedRows || len(parts) != expectedParts {
		return fmt.Errorf("full source coverage mismatch")
	}
	for j, n := range idx.Missing {
		if n != c.ExpectedMissing[j] {
			return fmt.Errorf("missing count differs in column %d", j)
		}
	}
	idx.HashPartsNS = time.Since(hashStart).Nanoseconds()
	idx.WallNS = time.Since(start).Nanoseconds()
	idx.Complete = true
	return writeJSON(filepath.Join(out, "index.json"), idx)
}

type workerResult struct {
	Complete   bool                  `json:"complete"`
	Input      partition             `json:"input"`
	ControlSHA string                `json:"control_sha256"`
	Cache      verimask.DatasetCache `json:"cache"`
	Build      verimask.BuildMetrics `json:"build"`
	Stats      verimask.BatchStats   `json:"stats"`
	ReadNS     int64                 `json:"input_read_ns"`
	SaveNS     int64                 `json:"save_ns"`
	RestoreNS  int64                 `json:"restore_ns"`
	CheckNS    int64                 `json:"native_and_exact_value_check_ns"`
	WallNS     int64                 `json:"wall_ns"`
	Checked    int                   `json:"sampled_records"`
}

func loadPart(controlPath, inputDir string, id uint64) (control, inputIndex, partition, verimask.Dataset, error) {
	c, pin, e := readControl(controlPath)
	if e != nil {
		return c, inputIndex{}, partition{}, verimask.Dataset{}, e
	}
	var idx inputIndex
	if e = readJSON(filepath.Join(inputDir, "index.json"), &idx); e != nil {
		return c, idx, partition{}, verimask.Dataset{}, e
	}
	if !idx.Complete || idx.ControlSHA != pin {
		return c, idx, partition{}, verimask.Dataset{}, fmt.Errorf("input pin/status")
	}
	for _, p := range idx.Parts {
		if p.ID == id {
			a, e := artifact(filepath.Join(inputDir, p.File))
			if e != nil || a != p.Data {
				return c, idx, p, verimask.Dataset{}, fmt.Errorf("input partition digest")
			}
			f, e := os.Open(filepath.Join(inputDir, p.File))
			if e != nil {
				return c, idx, p, verimask.Dataset{}, e
			}
			defer f.Close()
			r := bufio.NewReaderSize(f, 65536)
			d := verimask.Dataset{ID: id, Records: make([]verimask.Record, p.Rows)}
			for _, s := range p.Attributes {
				d.Attributes = append(d.Attributes, verimask.Text(s))
			}
			for i := range d.Records {
				var b [184]byte
				if _, e = io.ReadFull(r, b[:]); e != nil {
					return c, idx, p, d, e
				}
				d.Records[i].ID = binary.BigEndian.Uint64(b[:8])
				d.Records[i].Values = make([]verimask.Value, 22)
				for j := 0; j < 22; j++ {
					d.Records[i].Values[j] = verimask.Numeric(int64(binary.BigEndian.Uint64(b[8+j*8 : 16+j*8])))
				}
			}
			return c, idx, p, d, nil
		}
	}
	return c, idx, partition{}, verimask.Dataset{}, fmt.Errorf("unknown dataset ID")
}
func samples(n int) []int {
	out := []int{}
	for _, i := range []int{0, n / 2, n - 1} {
		if len(out) == 0 || i != out[len(out)-1] {
			out = append(out, i)
		}
	}
	return out
}
func buildOne(controlPath, inputDir, out string, id uint64) error {
	start := time.Now()
	c, idx, p, data, e := loadPart(controlPath, inputDir, id)
	if e != nil {
		return e
	}
	readNS := time.Since(start).Nanoseconds()
	b, metrics, e := verimask.BuildBatchMeasured(c.Schema, []verimask.Dataset{data})
	if e != nil {
		return e
	}
	checkStart := time.Now()
	for _, i := range samples(p.Rows) {
		if e = b.VerifyRecord(0, i); e != nil {
			return e
		}
	}
	checkNS := time.Since(checkStart).Nanoseconds()
	root, e := b.DatasetRoot(0)
	if e != nil {
		return e
	}
	stats := b.Stats()
	saveStart := time.Now()
	meta, e := b.Save(filepath.Join(out, "state"))
	if e != nil {
		return e
	}
	saveNS := time.Since(saveStart).Nanoseconds()
	b = nil
	runtime.GC()
	restoreStart := time.Now()
	b, e = verimask.LoadBatch(filepath.Join(out, "state"), *meta)
	if e != nil {
		return e
	}
	restoreNS := time.Since(restoreStart).Nanoseconds()
	checkStart = time.Now()
	for _, i := range samples(p.Rows) {
		if e = b.VerifyRecord(0, i); e != nil {
			return e
		}
	}
	for i, r := range data.Records {
		for j, o := range c.Schema.Fields {
			leaf, e := b.Leaf(0, i, o)
			if e != nil || leaf.DatasetID != id || leaf.RecordID != r.ID || leaf.Value.Number != r.Values[j].Number {
				return fmt.Errorf("exact saved field value/ID differs")
			}
		}
	}
	for j, o := range c.Schema.Attributes {
		leaf, e := b.Leaf(0, 0, o)
		if e != nil || string(leaf.Value.Bytes) != p.Attributes[j] {
			return fmt.Errorf("saved attribute differs")
		}
	}
	checkNS += time.Since(checkStart).Nanoseconds()
	cache := verimask.DatasetCache{ID: id, Root: root.String(), Records: p.Rows, Directory: fmt.Sprintf("datasets/%012d/state", id), Batch: *meta}
	return writeJSON(filepath.Join(out, "result.json"), workerResult{true, p, idx.ControlSHA, cache, metrics, stats, readNS, saveNS, restoreNS, checkNS, time.Since(start).Nanoseconds(), 2 * len(samples(p.Rows))})
}

func finalize(controlPath, inputDir, built, out string) error {
	start := time.Now()
	c, pin, e := readControl(controlPath)
	if e != nil {
		return e
	}
	var idx inputIndex
	if e = readJSON(filepath.Join(inputDir, "index.json"), &idx); e != nil {
		return e
	}
	if !idx.Complete || idx.ControlSHA != pin {
		return fmt.Errorf("input pin")
	}
	grouped := map[string][]verimask.DatasetCache{}
	var results []workerResult
	hashStart := time.Now()
	for _, p := range idx.Parts {
		var result workerResult
		if e = readJSON(filepath.Join(built, fmt.Sprintf("datasets/%012d/result.json", p.ID)), &result); e != nil {
			return e
		}
		if !result.Complete || result.Input.ID != p.ID || result.Input.Data != p.Data || result.ControlSHA != pin || result.Cache.Records != p.Rows || result.Cache.ID != p.ID {
			return fmt.Errorf("incomplete/different dataset cache")
		}
		a, e := artifact(filepath.Join(built, result.Cache.Directory, "batch.gob"))
		if e != nil || a != result.Cache.Batch.Data {
			return fmt.Errorf("saved dataset changed")
		}
		grouped[p.Month] = append(grouped[p.Month], result.Cache)
		results = append(results, result)
	}
	hashNS := time.Since(hashStart).Nanoseconds()
	months := make([]string, 0, len(grouped))
	for m := range grouped {
		months = append(months, m)
	}
	sort.Strings(months)
	type monthRow struct {
		Month    string                     `json:"month"`
		Metadata verimask.PartitionMetadata `json:"metadata"`
		BuildNS  int64                      `json:"aggregate_build_save_ns"`
		CheckNS  int64                      `json:"readback_check_ns"`
	}
	var rows []monthRow
	for _, m := range months {
		refs := grouped[m]
		sort.Slice(refs, func(i, j int) bool { return refs[i].ID < refs[j].ID })
		t := time.Now()
		meta, e := verimask.FinalizePartition(filepath.Join(out, m), c.Schema, refs)
		if e != nil {
			return e
		}
		buildNS := time.Since(t).Nanoseconds()
		t = time.Now()
		if e = verimask.VerifyPartition(built, filepath.Join(out, m), *meta); e != nil {
			return e
		}
		for _, i := range samples(len(refs)) {
			b, e := verimask.LoadPartitionDataset(built, filepath.Join(out, m), *meta, i)
			if e != nil {
				return e
			}
			for _, ri := range samples(refs[i].Records) {
				if e = b.VerifyRecord(0, ri); e != nil {
					return e
				}
			}
			b = nil
			runtime.GC()
		}
		rows = append(rows, monthRow{m, *meta, buildNS, time.Since(t).Nanoseconds()})
		fmt.Println("Verified monthly IMT", m, len(refs), "datasets")
	}
	if len(rows) != 13 {
		return fmt.Errorf("month coverage")
	}
	return writeJSON(filepath.Join(out, "roots.json"), map[string]any{"complete": true, "control_sha256": pin, "schema": c.Schema, "records": idx.Rows, "datasets": len(idx.Parts), "months": rows, "cache_hash_ns": hashNS, "wall_ns": time.Since(start).Nanoseconds(), "scope": "13 actual monthly IMTs. Dataset private cache wrapper roots are not monthly roots. No CH/RO/PC, Compile/Setup or DC registration."})
}
func main() {
	phase := flag.String("phase", "import", "import/build/finalize")
	ctrl := flag.String("control", "", "Frozen control JSON")
	source := flag.String("source", "", "Frozen source root")
	in := flag.String("input", "", "Complete binary partition directory")
	out := flag.String("out", "", "New output directory")
	built := flag.String("built", "", "Completed dataset cache root")
	id := flag.Uint64("id", 0, "Vehicle-month ID")
	flag.Parse()
	if *ctrl == "" || *out == "" {
		fmt.Fprintln(os.Stderr, "control and out required")
		os.Exit(1)
	}
	if e := os.Mkdir(*out, 0700); e != nil {
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
	var e error
	switch *phase {
	case "import":
		e = importAll(*ctrl, *source, *out)
	case "build":
		e = buildOne(*ctrl, *in, *out, *id)
	case "finalize":
		e = finalize(*ctrl, *in, *built, *out)
	default:
		e = fmt.Errorf("phase")
	}
	if e != nil {
		writeJSON(filepath.Join(*out, "failure.json"), map[string]string{"error": e.Error()})
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
}
