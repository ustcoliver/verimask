package main

import (
	"github.com/ustcoliver/verimask/payment"
	"testing"
)

func TestBatchPlanRejectsMixedPaymentProfiles(t *testing.T) {
	p, err := newBatchPlan(requestFixture(), 1025, "selection")
	if err != nil {
		t.Fatal(err)
	}
	p.Requests[1].PaymentAlgorithm = payment.SHA256
	if err := p.validate(1025); err == nil {
		t.Fatal("mixed payment algorithms accepted within one proving batch")
	}
}
