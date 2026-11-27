package main

import (
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"math"
	"os"
	"path/filepath"
)

// customInput uses the core Schema/Dataset format. Numeric values are already
// exact fixed-point integers; the importer never rounds floating-point input.
type customInput struct {
	Schema   verimask.Schema    `json:"schema"`
	Datasets []verimask.Dataset `json:"datasets"`
}

func synthetic(count int) customInput {
	c := verimask.IMTConfig{Schema: 1, FieldDepth: 5, RecordDepth: 0, AttributeDepth: 0, AggregateDepth: 0}
	for (1 << c.RecordDepth) < count {
		c.RecordDepth++
	}
	c.DMax = c.FieldDepth + c.RecordDepth + 1
	x := customInput{Schema: verimask.Schema{Config: c}}
	for j := 0; j < 22; j++ {
		x.Schema.Fields = append(x.Schema.Fields, verimask.Object{Kind: verimask.Field, ID: uint64(j + 1), Position: j, Type: verimask.Number})
	}
	x.Schema.Attributes = []verimask.Object{{Kind: verimask.Attribute, ID: 101, Position: 0, Type: verimask.Bytes, MaxBytes: 4}}
	d := verimask.Dataset{ID: 1, Attributes: []verimask.Value{verimask.Text("EV")}}
	for i := 0; i < count; i++ {
		r := verimask.Record{ID: uint64(i + 1)}
		for j := 0; j < 22; j++ {
			r.Values = append(r.Values, verimask.Numeric(int64(i+j)))
		}
		r.Values[6] = verimask.Numeric(3000000000000000)
		r.Values[4] = verimask.Numeric(123456789000)
		r.Values[5] = verimask.Numeric(-123456789000)
		d.Records = append(d.Records, r)
	}
	x.Datasets = []verimask.Dataset{d}
	return x
}

func ingest(input, out string, count int) {
	if count < 1 || count > 1024 {
		panic("records must be 1..1024")
	}
	var x customInput
	if input != "" {
		read(input, &x)
	} else {
		x = synthetic(count)
	}
	must(x.Schema.Validate())
	must(os.Mkdir(out, 0700))
	write(filepath.Join(out, "input.json"), x)
	sel := selection{Complete: true, Schema: x.Schema, FieldBounds: map[int][2]int64{}}
	if len(x.Schema.Fields) != 22 {
		panic("map custom input to the documented 22-field layout")
	}
	sel.RequestedFields = []int{6, 4, 5}
	for j := 0; j < 22; j++ {
		if j != 6 && j != 4 && j != 5 {
			sel.RequestedFields = append(sel.RequestedFields, j)
		}
		sel.FieldBounds[j] = [2]int64{math.MaxInt64, math.MinInt64}
	}
	for _, d := range x.Datasets {
		for _, r := range d.Records {
			if len(r.Values) != 22 {
				panic("expected 22 numeric fields")
			}
			for j, v := range r.Values {
				if v.Number < sel.FieldBounds[j][0] {
					q := sel.FieldBounds[j]
					q[0] = v.Number
					sel.FieldBounds[j] = q
				}
				if v.Number > sel.FieldBounds[j][1] {
					q := sel.FieldBounds[j]
					q[1] = v.Number
					sel.FieldBounds[j] = q
				}
			}
		}
	}
	b, e := verimask.BuildBatch(x.Schema, x.Datasets)
	must(e)
	sel.Roots = []string{b.Root.String()}
	prep := filepath.Join(out, "all-input")
	must(os.Mkdir(prep, 0700))
	c, e := configuration(sel)
	must(e)
	index := 0
	for di, d := range x.Datasets {
		if len(d.Attributes) < 1 {
			panic("missing vehicle type")
		}
		for ri, r := range d.Records {
			if index >= count {
				break
			}
			if len(r.Values) != 22 {
				panic("expected 22 numeric fields")
			}
			sr := selectedRecord{DatasetID: d.ID, RecordIndex: ri, RecordID: r.ID, Type: string(d.Attributes[0].Bytes), Speed: r.Values[6].Number, Latitude: r.Values[4].Number, Longitude: r.Values[5].Number}
			sr.LatitudeOutput = sr.Latitude / 1000000 * 1000000
			sr.LongitudeOutput = sr.Longitude / 1000000 * 1000000
			// These presentation fields use mathematical floor, including negative values.
			if sr.Latitude < 0 && sr.Latitude%1000000 != 0 {
				sr.LatitudeOutput -= 1000000
			}
			if sr.Longitude < 0 && sr.Longitude%1000000 != 0 {
				sr.LongitudeOutput -= 1000000
			}
			sel.Records = append(sel.Records, sr)
			p := prepared{Selection: sr}
			for j, o := range c.RO.Objects {
				l, e := b.Leaf(di, ri, o)
				must(e)
				_, e = verimask.MaskOutput(c.CH[j], c.Params[j], l.Value)
				must(e)
				p.Leaves = append(p.Leaves, l)
			}
			p.RO, e = verimask.AssignRO(c.RO, b, di, ri, verimask.Int(0), c.Roots, 0)
			must(e)
			saveInput(prep, index, p)
			index++
		}
	}
	if index != count {
		panic(fmt.Sprintf("input has %d records; requested %d", index, count))
	}
	write(filepath.Join(out, "selection.json"), sel)
	write(filepath.Join(out, "ingest.json"), map[string]any{"complete": true, "records": count, "synthetic": input == "", "scope": "Fresh roots from this input; not the full VED paper roots"})
}
