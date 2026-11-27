package main

import (
	"crypto/sha256"
	"encoding/gob"
	"encoding/hex"
	"encoding/json"
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"os"
	"path/filepath"
	"reflect"
	"sync"
	"sync/atomic"
	"time"
)

func pin(path string) (verimask.Artifact, error) {
	b, err := os.ReadFile(path)
	hash := sha256.Sum256(b)
	return verimask.Artifact{Bytes: int64(len(b)), SHA256: hex.EncodeToString(hash[:])}, err
}
func readJSON(path string, value any) error {
	b, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(b, value)
}
func prepare(sel selection, out string, jobs int, resume bool) error {
	if jobs < 1 || jobs > 16 {
		return fmt.Errorf("prepare jobs must be 1..16")
	}
	start := time.Now()
	c, e := configuration(sel)
	if e != nil {
		return e
	}
	a, e := pin(filepath.Join(sel.Run, "months/roots.json"))
	if e != nil {
		return e
	}
	if a.SHA256 != sel.RootsSHA {
		return fmt.Errorf("roots pin differs")
	}
	var months struct {
		Months []struct {
			Month    string                     `json:"month"`
			Metadata verimask.PartitionMetadata `json:"metadata"`
		} `json:"months"`
	}
	if e = readJSON(filepath.Join(sel.Run, "months/roots.json"), &months); e != nil {
		return e
	}
	if e = os.Mkdir(out, 0700); e != nil && !(resume && os.IsExist(e)) {
		return e
	}
	groups := map[uint64][]int{}
	order := []uint64{}
	for i, r := range sel.Records {
		if _, ok := groups[r.DatasetID]; !ok {
			order = append(order, r.DatasetID)
		}
		groups[r.DatasetID] = append(groups[r.DatasetID], i)
	}
	var loadNS, assignmentNS, reused int64
	buildGroup := func(id uint64) error {
		var e error
		found := 0
		if resume {
			for _, i := range groups[id] {
				f, err := os.Open(filepath.Join(out, fmt.Sprintf("%04d.gob", i)))
				if os.IsNotExist(err) {
					continue
				}
				if err != nil {
					return err
				}
				var p prepared
				err = gob.NewDecoder(f).Decode(&p)
				f.Close()
				if err != nil || !reflect.DeepEqual(p.Selection, sel.Records[i]) || p.RO == nil || !reflect.DeepEqual(p.RO.Config, c.RO) || len(p.Leaves) != 4 {
					return fmt.Errorf("resume record differs: %d", i)
				}
				found++
			}
			if found == len(groups[id]) {
				atomic.AddInt64(&reused, int64(found))
				return nil
			}
			if found != 0 {
				return fmt.Errorf("partial dataset preparation: %d", id)
			}
		}
		first := sel.Records[groups[id][0]]
		mi := -1
		di := -1
		for j, m := range months.Months {
			if m.Month == first.Month {
				mi = j
				for k, d := range m.Metadata.Datasets {
					if d.ID == id {
						di = k
						break
					}
				}
				break
			}
		}
		if mi < 0 || di < 0 {
			return fmt.Errorf("selected dataset absent")
		}
		t := time.Now()
		b, e := verimask.LoadPartitionDataset(sel.Run, filepath.Join(sel.Run, "months", first.Month), months.Months[mi].Metadata, di)
		if e != nil {
			return e
		}
		atomic.AddInt64(&loadNS, time.Since(t).Nanoseconds())
		for _, i := range groups[id] {
			r := sel.Records[i]
			t = time.Now()
			p := prepared{Selection: r}
			if e = b.VerifyRecord(0, r.RecordIndex); e != nil {
				return e
			}
			expected := []verimask.Value{verimask.Text(r.Type), verimask.Numeric(r.Speed), verimask.Numeric(r.Latitude), verimask.Numeric(r.Longitude)}
			for j, o := range c.RO.Objects {
				leaf, e := b.Leaf(0, r.RecordIndex, o)
				if e != nil {
					return e
				}
				if leaf.DatasetID != id || (o.Kind == verimask.Field && leaf.RecordID != r.RecordID) || leaf.Value.Number != expected[j].Number || string(leaf.Value.Bytes) != string(expected[j].Bytes) {
					return fmt.Errorf("source leaf differs at %d/%d", i, j)
				}
				out, e := verimask.MaskOutput(c.CH[j], c.Params[j], leaf.Value)
				if e != nil {
					return e
				}
				if j == 2 && out[0].Number != r.LatitudeOutput || j == 3 && out[0].Number != r.LongitudeOutput {
					return fmt.Errorf("coordinate output differs")
				}
				p.Leaves = append(p.Leaves, leaf)
			}
			p.RO, e = verimask.AssignRO(c.RO, b, 0, r.RecordIndex, verimask.Int(0), c.Roots, mi)
			if e != nil {
				return e
			}
			atomic.AddInt64(&assignmentNS, time.Since(t).Nanoseconds())
			f, e := os.OpenFile(filepath.Join(out, fmt.Sprintf("%04d.gob", i)), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
			if e != nil {
				return e
			}
			e = gob.NewEncoder(f).Encode(p)
			ce := f.Close()
			if e != nil {
				return e
			}
			if ce != nil {
				return ce
			}
		}
		fmt.Println("prepared dataset", id, "records", len(groups[id]))
		b = nil
		return nil
	}
	var wg sync.WaitGroup
	slots := make(chan struct{}, jobs)
	errors := make(chan error, len(order))
	for _, id := range order {
		slots <- struct{}{}
		wg.Add(1)
		go func(id uint64) {
			defer wg.Done()
			defer func() { <-slots }()
			if e := buildGroup(id); e != nil {
				errors <- e
			}
		}(id)
	}
	wg.Wait()
	close(errors)
	for e := range errors {
		return e
	}
	return writeJSON(filepath.Join(out, "prepare.json"), map[string]any{"complete": true, "records": len(sel.Records), "datasets": len(groups), "jobs": jobs, "reused_prepared_records": reused, "load_ns": loadNS, "assignment_and_native_check_ns": assignmentNS, "wall_ns": time.Since(start).Nanoseconds(), "scope": "existing IMT state only; no Compile/Setup/proof; resumed wall excludes earlier preparation"})
}
