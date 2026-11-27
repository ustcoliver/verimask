// Variable-field requests over the same frozen real VED records and IMTs.
package main

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	verimask "github.com/ustcoliver/verimask/circuits"
	"math/big"
	"reflect"
)

type selectedRecord struct {
	DatasetID       uint64 `json:"dataset_id"`
	Month           string `json:"month"`
	Vehicle         uint64 `json:"vehicle"`
	RecordIndex     int    `json:"record_index"`
	RecordID        uint64 `json:"record_id"`
	Type            string `json:"type"`
	Speed           int64  `json:"speed"`
	Latitude        int64  `json:"latitude"`
	Longitude       int64  `json:"longitude"`
	LatitudeOutput  int64  `json:"latitude_output"`
	LongitudeOutput int64  `json:"longitude_output"`
}
type selection struct {
	Complete        bool             `json:"complete"`
	Run             string           `json:"run"`
	Schema          verimask.Schema  `json:"schema"`
	Roots           []string         `json:"roots"`
	RootsSHA        string           `json:"roots_sha256"`
	Records         []selectedRecord `json:"records"`
	RequestedFields []int            `json:"requested_fields"`
	FieldBounds     map[int][2]int64 `json:"field_bounds"`
}
type prepared struct {
	Selection selectedRecord
	Leaves    []verimask.Leaf
	RO        *verimask.ROCircuit
}

type config struct {
	CH     []verimask.CHConfig
	Params []verimask.CHParameters
	RO     verimask.ROConfig
	Roots  []*big.Int
}

func number(s string) (*big.Int, error) {
	n, ok := new(big.Int).SetString(s, 10)
	if !ok {
		return nil, fmt.Errorf("invalid integer")
	}
	return n, nil
}
func configuration(sel selection) (config, error) {
	c := config{}
	if !sel.Complete || len(sel.Roots) < 1 || len(sel.Schema.Fields) != 22 || len(sel.Schema.Attributes) < 1 {
		return c, fmt.Errorf("expected a complete selection with 22 numeric fields and a vehicle-type attribute")
	}
	if len(sel.RequestedFields) < 3 || len(sel.RequestedFields) > 22 || !reflect.DeepEqual(sel.RequestedFields[:3], []int{6, 4, 5}) {
		return c, fmt.Errorf("fields must start with original positions 6,4,5")
	}
	seen := map[int]bool{}
	for _, f := range sel.RequestedFields {
		if f < 0 || f >= 22 || seen[f] {
			return c, fmt.Errorf("invalid or duplicate field")
		}
		seen[f] = true
	}
	objects := []verimask.Object{sel.Schema.Attributes[0], sel.Schema.Fields[6], sel.Schema.Fields[4], sel.Schema.Fields[5]}
	c.CH = []verimask.CHConfig{
		{Schema: sel.Schema.Config.Schema, Object: objects[0], Constraint: verimask.Subset, Mask: verimask.Identity, Candidates: 2},
		{Schema: sel.Schema.Config.Schema, Object: objects[1], Constraint: verimask.Range, Mask: verimask.Identity},
		{Schema: sel.Schema.Config.Schema, Object: objects[2], Constraint: verimask.Range, Mask: verimask.Precision},
		{Schema: sel.Schema.Config.Schema, Object: objects[3], Constraint: verimask.Range, Mask: verimask.Precision},
	}
	c.Params = []verimask.CHParameters{
		{Candidates: []verimask.Value{verimask.Text("PHEV"), verimask.Text("EV")}},
		{Min: verimask.Numeric(20 * 100000000000000), Max: verimask.Numeric(80 * 100000000000000)},
		{Min: verimask.Numeric(-90 * 10000000000), Max: verimask.Numeric(90 * 10000000000), Quantum: 1000000},
		{Min: verimask.Numeric(-180 * 10000000000), Max: verimask.Numeric(180 * 10000000000), Quantum: 1000000},
	}
	for _, f := range sel.RequestedFields[3:] {
		bounds, ok := sel.FieldBounds[f]
		if !ok || bounds[0] > bounds[1] {
			return c, fmt.Errorf("missing field bounds: %d", f)
		}
		o := sel.Schema.Fields[f]
		objects = append(objects, o)
		c.CH = append(c.CH, verimask.CHConfig{Schema: sel.Schema.Config.Schema, Object: o, Constraint: verimask.Range, Mask: verimask.Identity})
		c.Params = append(c.Params, verimask.CHParameters{Min: verimask.Numeric(bounds[0]), Max: verimask.Numeric(bounds[1])})
	}
	c.RO = verimask.ROConfig{IMT: sel.Schema.Config, Objects: objects, Roots: len(sel.Roots)}
	for _, s := range sel.Roots {
		n, e := number(s)
		if e != nil {
			return c, e
		}
		c.Roots = append(c.Roots, n)
	}
	return c, c.RO.Validate()
}
func shapes(c config) (map[string]frontend.Circuit, error) {
	out := map[string]frontend.Circuit{}
	for i, ch := range c.CH {
		x, e := verimask.NewCH(ch)
		if e != nil {
			return nil, e
		}
		out[fmt.Sprintf("ch%d", i)] = x
	}
	r, e := verimask.NewRO(c.RO)
	out["ro"] = r
	return out, e
}
