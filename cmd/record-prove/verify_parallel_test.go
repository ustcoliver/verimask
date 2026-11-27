package main

import (
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestParallelVerificationCoverageAndConcurrency(t *testing.T) {
	var seen [101]atomic.Int32
	var active, peak atomic.Int32
	err := runRecordWorkers(len(seen), 4, func(worker int) func(int) {
		return func(record int) {
			current := active.Add(1)
			for old := peak.Load(); current > old; old = peak.Load() {
				if peak.CompareAndSwap(old, current) {
					break
				}
			}
			time.Sleep(time.Millisecond)
			seen[record].Add(1)
			active.Add(-1)
		}
	})
	if err != nil || peak.Load() < 2 || peak.Load() > 4 {
		t.Fatalf("concurrency: peak=%d, error=%v", peak.Load(), err)
	}
	for record := range seen {
		if seen[record].Load() != 1 {
			t.Fatalf("record %d checked %d times", record, seen[record].Load())
		}
	}
}

func TestParallelVerificationRejectsFailedRecord(t *testing.T) {
	err := runRecordWorkers(100, 4, func(int) func(int) {
		return func(record int) {
			if record == 3 {
				panic("tampered public input")
			}
		}
	})
	if err == nil || !strings.Contains(err.Error(), "tampered public input") {
		t.Fatalf("failed verification accepted: %v", err)
	}
}

func TestParallelVerificationRejectsWorkerInitializationFailure(t *testing.T) {
	err := runRecordWorkers(100, 4, func(int) func(int) {
		panic("wrong verification key")
	})
	if err == nil || !strings.Contains(err.Error(), "wrong verification key") {
		t.Fatalf("initialization failure accepted: %v", err)
	}
}

func TestParallelVerificationWorkerBounds(t *testing.T) {
	for _, workers := range []int{0, -1, 97} {
		if runRecordWorkers(1, workers, nil) == nil {
			t.Fatalf("accepted invalid concurrency %d", workers)
		}
	}
	var called atomic.Int32
	if err := runRecordWorkers(1, 48, func(int) func(int) {
		return func(int) { called.Add(1) }
	}); err != nil || called.Load() != 1 {
		t.Fatalf("single record coverage: %d, %v", called.Load(), err)
	}
}
