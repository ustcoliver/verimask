package main

import (
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"reflect"
)

const requestRecords = 1024
const maxBatchRecords = 100000

// A proving batch can cover several independent, valid request contexts.
// The protocol's per-round record limit remains unchanged.
type batchPlan struct {
	Request      verimask.RoundRequest   `json:"request"`
	Requests     []verimask.RoundRequest `json:"requests,omitempty"`
	Records      int                     `json:"records,omitempty"`
	SelectionSHA string                  `json:"selection_sha256"`
}

func newBatchPlan(template verimask.RoundRequest, records int, selectionSHA string) (batchPlan, error) {
	p := batchPlan{Records: records, SelectionSHA: selectionSHA}
	if records < 1 || records > maxBatchRecords {
		return p, fmt.Errorf("invalid proving batch size")
	}
	for offset := 0; offset < records; offset += requestRecords {
		r := template
		r.Records = min(requestRecords, records-offset)
		var err error
		r.SID, err = verimask.RandomBlind()
		if err != nil {
			return p, err
		}
		r.Tau, err = verimask.RandomBlind()
		if err != nil {
			return p, err
		}
		p.Requests = append(p.Requests, r)
	}
	p.Request = p.Requests[0]
	return p, p.validate(records)
}

func (p batchPlan) count() int {
	if len(p.Requests) == 0 {
		return p.Request.Records // Original small-batch plan format.
	}
	return p.Records
}

func (p batchPlan) requestForRecord(record int) (verimask.RoundRequest, int) {
	if record < 0 || record >= p.count() {
		panic("record outside proving batch")
	}
	if len(p.Requests) == 0 {
		return p.Request, record
	}
	return p.Requests[record/requestRecords], record % requestRecords
}

func (p batchPlan) validate(available int) error {
	if p.count() < 1 || p.count() > available || p.count() > maxBatchRecords {
		return fmt.Errorf("proving batch outside selected records")
	}
	if len(p.Requests) == 0 {
		return p.Request.Validate()
	}
	if len(p.Requests) != (p.Records+requestRecords-1)/requestRecords || !reflect.DeepEqual(p.Request, p.Requests[0]) {
		return fmt.Errorf("invalid request coverage")
	}
	sids, taus := map[string]bool{}, map[string]bool{}
	for index, r := range p.Requests {
		if err := r.Validate(); err != nil {
			return err
		}
		if r.Records != min(requestRecords, p.Records-index*requestRecords) ||
			!reflect.DeepEqual(r.CH, p.Request.CH) || !reflect.DeepEqual(r.Parameters, p.Request.Parameters) ||
			!reflect.DeepEqual(r.RO, p.Request.RO) || !reflect.DeepEqual(r.Roots, p.Request.Roots) ||
			r.Round != p.Request.Round || r.PaymentAlgorithm != p.Request.PaymentAlgorithm || !reflect.DeepEqual(r.PaymentAnchor, p.Request.PaymentAnchor) {
			return fmt.Errorf("request coverage or configuration differs")
		}
		if sids[r.SID.String()] || taus[r.Tau.String()] {
			return fmt.Errorf("repeated request context")
		}
		sids[r.SID.String()], taus[r.Tau.String()] = true, true
	}
	return nil
}
