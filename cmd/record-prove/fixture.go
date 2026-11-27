// Fixture definitions copied unchanged from the frozen VED proof experiment.
package main

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	verimask "github.com/ustcoliver/verimask/circuits"
	"math/big"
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
	Complete bool             `json:"complete"`
	Run      string           `json:"run"`
	Schema   verimask.Schema  `json:"schema"`
	Roots    []string         `json:"roots"`
	RootsSHA string           `json:"roots_sha256"`
	Records  []selectedRecord `json:"records"`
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
		return c, fmt.Errorf("not complete VED selection")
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
