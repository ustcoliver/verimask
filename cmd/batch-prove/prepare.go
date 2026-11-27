package main

import (
	"crypto/sha256"
	"encoding/gob"
	"encoding/hex"
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"math"
	"os"
	"path/filepath"
	"reflect"
)

func validatePlan(sel selection, p batchPlan) {
	c, e := configuration(sel)
	must(e)
	must(p.Request.Validate())
	if p.Request.Records != len(sel.Records) || !reflect.DeepEqual(p.Request.CH, c.CH) || !reflect.DeepEqual(p.Request.Parameters, c.Params) || !reflect.DeepEqual(p.Request.RO, c.RO) || !reflect.DeepEqual(p.Request.Roots, c.Roots) {
		panic("plan/request configuration mismatch")
	}
}

func saveInput(dir string, i int, x prepared) {
	path := filepath.Join(dir, fmt.Sprintf("%04d.gob", i))
	if _, e := os.Stat(path); e == nil {
		f, e := os.Open(path)
		must(e)
		var old prepared
		must(gob.NewDecoder(f).Decode(&old))
		must(f.Close())
		if !reflect.DeepEqual(old, x) {
			panic("existing prepared input differs")
		}
		return
	}
	f, e := os.Create(path + ".tmp")
	must(e)
	must(gob.NewEncoder(f).Encode(x))
	must(f.Close())
	must(os.Rename(path+".tmp", path))
}

// Read existing monthly IMTs. No tree or proof generation.
func exportInputs(sel selection, rawRoot, out string, count int) {
	if count != len(sel.Records) || count < 1 {
		panic("export count/selection mismatch")
	}
	if len(sel.RequestedFields) != 22 {
		panic("export requires all 22 fields")
	}
	c, e := configuration(sel)
	must(e)
	b, e := os.ReadFile(filepath.Join(rawRoot, "months/roots.json"))
	must(e)
	hash := sha256.Sum256(b)
	if hex.EncodeToString(hash[:]) != sel.RootsSHA {
		panic("root-list input hash mismatch")
	}
	var months struct {
		Months []struct {
			Month    string                     `json:"month"`
			Metadata verimask.PartitionMetadata `json:"metadata"`
		} `json:"months"`
	}
	read(filepath.Join(rawRoot, "months/roots.json"), &months)
	if len(months.Months) != len(c.Roots) {
		panic("monthly root count differs")
	}
	must(os.MkdirAll(out, 0700))
	bounds := map[int][2]int64{}
	for _, f := range sel.RequestedFields {
		bounds[f] = [2]int64{math.MaxInt64, math.MinInt64}
	}
	groups := map[uint64][]int{}
	order := []uint64{}
	for i, r := range sel.Records {
		if _, ok := groups[r.DatasetID]; !ok {
			order = append(order, r.DatasetID)
		}
		groups[r.DatasetID] = append(groups[r.DatasetID], i)
	}
	for _, id := range order {
		first := sel.Records[groups[id][0]]
		mi, di := -1, -1
		for j, m := range months.Months {
			if m.Metadata.Root != c.Roots[j].String() || !reflect.DeepEqual(m.Metadata.Schema, sel.Schema) {
				panic("source monthly root/schema mismatch")
			}
			if m.Month == first.Month {
				for k, d := range m.Metadata.Datasets {
					if d.ID == id {
						mi, di = j, k
					}
				}
			}
		}
		if mi < 0 || di < 0 {
			panic("source dataset absent")
		}
		batch, e := verimask.LoadPartitionDataset(rawRoot, filepath.Join(rawRoot, "months", first.Month), months.Months[mi].Metadata, di)
		must(e)
		for _, i := range groups[id] {
			r := sel.Records[i]
			must(batch.VerifyRecord(0, r.RecordIndex))
			x := prepared{Selection: r}
			expected := []verimask.Value{verimask.Text(r.Type), verimask.Numeric(r.Speed), verimask.Numeric(r.Latitude), verimask.Numeric(r.Longitude)}
			for j, o := range c.RO.Objects {
				leaf, e := batch.Leaf(0, r.RecordIndex, o)
				must(e)
				if leaf.DatasetID != r.DatasetID || o.Kind == verimask.Field && leaf.RecordID != r.RecordID {
					panic("source record identity differs")
				}
				if j < 4 && !reflect.DeepEqual(leaf.Value, expected[j]) {
					panic("original four source values differ")
				}
				if o.Kind == verimask.Field {
					f := o.Position
					v := leaf.Value.Number
					q := bounds[f]
					if v < q[0] {
						q[0] = v
					}
					if v > q[1] {
						q[1] = v
					}
					bounds[f] = q
				}
				x.Leaves = append(x.Leaves, leaf)
			}
			x.RO, e = verimask.AssignRO(c.RO, batch, 0, r.RecordIndex, verimask.Int(0), c.Roots, mi)
			must(e)
			saveInput(out, i, x)
		}
		fmt.Println("exported existing dataset", id, "records", len(groups[id]))
	}
	write(filepath.Join(out, "export.json"), map[string]any{"complete": true, "records": count, "field_bounds": bounds, "raw_root": rawRoot, "roots_sha256": sel.RootsSHA, "bounds_policy": "Observed minimum and maximum of each real numeric field over the frozen record set; added fields use Range+Identity. Original three field policies remain unchanged."})
}

func projectInputs(sel selection, allInput, out string) {
	c, e := configuration(sel)
	must(e)
	must(os.MkdirAll(out, 0700))
	for i := range sel.Records {
		f, e := os.Open(filepath.Join(allInput, fmt.Sprintf("%04d.gob", i)))
		must(e)
		var x prepared
		must(gob.NewDecoder(f).Decode(&x))
		must(f.Close())
		if !reflect.DeepEqual(x.Selection, sel.Records[i]) || len(x.Leaves) != 23 || len(x.RO.Config.Objects) != 23 {
			panic("all-field input mismatch")
		}
		original := x.RO
		projected := *original
		projected.Config = c.RO
		projected.Digests = nil
		projected.Leaves = nil
		projected.ObjectPaths = nil
		leaves := []verimask.Leaf{}
		for j, o := range c.RO.Objects {
			found := -1
			for k, leaf := range x.Leaves {
				if leaf.Object == o {
					found = k
					break
				}
			}
			if found < 0 {
				panic("requested field absent")
			}
			leaf := x.Leaves[found]
			hash, e := verimask.LeafHash(c.RO.IMT.Schema, leaf.DatasetID, leaf.RecordID, o, leaf.Value, leaf.Salt)
			must(e)
			if hash.Cmp(leaf.Hash) != 0 {
				panic("input leaf hash mismatch")
			}
			_, e = verimask.MaskOutput(c.CH[j], c.Params[j], leaf.Value)
			must(e)
			leaves = append(leaves, leaf)
			projected.Digests = append(projected.Digests, original.Digests[found])
			projected.Leaves = append(projected.Leaves, original.Leaves[found])
			projected.ObjectPaths = append(projected.ObjectPaths, original.ObjectPaths[found])
		}
		x.Leaves = leaves
		x.RO = &projected
		saveInput(out, i, x)
	}
	write(filepath.Join(out, "prepared.json"), map[string]any{"complete": true, "records": len(sel.Records), "fields": len(sel.RequestedFields), "ch_per_record": len(c.CH)})
}

func setupFields(sel selection, out string) {
	c, e := configuration(sel)
	must(e)
	sh, e := shapes(c)
	must(e)
	must(os.MkdirAll(filepath.Join(out, "trusted"), 0700))
	receiver := verimask.RoundReceiverConfig{}
	stats := map[string]any{}
	names := []string{}
	for i := range c.CH {
		names = append(names, name(i))
	}
	names = append(names, "ro")
	for _, n := range names {
		dir := filepath.Join(out, n)
		var s *verimask.Suite
		if _, e = os.Stat(filepath.Join(dir, "metadata.json")); e == nil {
			s, e = verimask.LoadSuite(dir, sh[n])
			must(e)
		} else {
			if _, err := os.Stat(dir); !os.IsNotExist(err) {
				panic("partial setup directory; retain it and use a new root")
			}
			fmt.Println("local test setup", n)
			s, e = verimask.TestSetup("groth16", sh[n])
			must(e)
			_, e = s.Save(dir)
			must(e)
		}
		refPath := filepath.Join(out, "trusted", n+"-reference.json")
		var ref verimask.VerifierReference
		if _, e = os.Stat(refPath); e == nil {
			read(refPath, &ref)
			_, e = verimask.LoadPublicVerifier(filepath.Join(out, "trusted", n), sh[n], ref)
			must(e)
		} else {
			ref, e = s.SaveVerifier(filepath.Join(out, "trusted", n), sh[n])
			must(e)
			write(refPath, ref)
		}
		if n == "ro" {
			receiver.RO = ref
		} else {
			receiver.CH = append(receiver.CH, ref)
		}
		constraints := s.CS.GetNbConstraints()
		domain := 1
		for domain < constraints {
			domain *= 2
		}
		stats[n] = map[string]any{"constraints": constraints, "ntt_domain": domain, "descriptor": s.Descriptor}
	}
	write(filepath.Join(out, "trusted/keys.json"), receiver)
	write(filepath.Join(out, "setup.json"), map[string]any{"complete": true, "fields": len(sel.RequestedFields), "ch_per_record": len(c.CH), "circuits": stats, "scope": "local test Groth16 Setup, excluded from proof generation time"})
}
