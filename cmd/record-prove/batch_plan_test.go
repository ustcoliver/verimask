package main

import (
	"encoding/json"
	verimask "github.com/ustcoliver/verimask/circuits"
	"github.com/ustcoliver/verimask/payment"
	"math/big"
	"testing"
)

func requestFixture() verimask.RoundRequest {
	_, _, ch, parameters, ro := verimask.SmokeFixture()
	return verimask.RoundRequest{SID: verimask.Int(1), Tau: verimask.Int(2), Round: 1, Records: 1,
		CH: ch, Parameters: parameters, RO: ro,
		Roots: []*big.Int{verimask.Int(1), verimask.Int(2), verimask.Int(3)}, PaymentAlgorithm: payment.Keccak256, PaymentAnchor: verimask.Int(4)}
}

func TestBatchPlanCoverageAndRequestBoundary(t *testing.T) {
	for _, count := range []int{1, 1024, 1025, 100000} {
		p, err := newBatchPlan(requestFixture(), count, "selection-sha")
		if err != nil {
			t.Fatal(err)
		}
		if p.count() != count || len(p.Requests) != (count+1023)/1024 {
			t.Fatalf("wrong request coverage for %d records", count)
		}
		for index := 0; index < count; index++ {
			r, local := p.requestForRecord(index)
			if local != index%1024 || local >= r.Records {
				t.Fatalf("record %d maps outside its request", index)
			}
		}
		if count > 1024 && p.Requests[0].SID.Cmp(p.Requests[1].SID) == 0 {
			t.Fatal("requests share a session")
		}
	}
	// The production round limit is still enforced.
	r := requestFixture()
	r.Records = 100000
	if r.Validate() == nil {
		t.Fatal("production round limit was relaxed")
	}
}

func TestBatchPlanRejectsTamperedCoverageAndContexts(t *testing.T) {
	p, err := newBatchPlan(requestFixture(), 1025, "sha")
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"record-count", "request-count", "oversized-round", "session", "challenge", "roots"} {
		t.Run(name, func(t *testing.T) {
			var bad batchPlan
			if err := json.Unmarshal(raw, &bad); err != nil {
				t.Fatal(err)
			}
			switch name {
			case "record-count":
				bad.Records--
			case "request-count":
				bad.Requests = bad.Requests[:1]
			case "oversized-round":
				bad.Requests[1].Records = 1025
			case "session":
				bad.Requests[1].SID = bad.Requests[0].SID
			case "challenge":
				bad.Requests[1].Tau = bad.Requests[0].Tau
			case "roots":
				bad.Requests[1].Roots[0] = verimask.Int(99)
			}
			if bad.validate(1025) == nil {
				t.Fatal("malformed batch accepted")
			}
		})
	}
	if p.validate(1024) == nil {
		t.Fatal("batch exceeds selected records")
	}
}
