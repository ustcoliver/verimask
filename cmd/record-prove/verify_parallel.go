package main

import (
	"context"
	"fmt"
	"sync"
	"sync/atomic"
)

// Each worker owns its verifier instances and record-local state. A panic in
// any check cancels dispatch and is returned to the caller, never as success.
func runRecordWorkers(records, workers int, factory func(int) func(int)) error {
	if records < 1 || workers < 1 || workers > 96 {
		return fmt.Errorf("invalid record verification concurrency: %d records, %d workers", records, workers)
	}
	workers = min(records, workers)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	jobs := make(chan int)
	var wg sync.WaitGroup
	var once sync.Once
	var firstError error
	var completed atomic.Int64
	for worker := 0; worker < workers; worker++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			currentRecord := -1
			defer func() {
				if problem := recover(); problem != nil {
					once.Do(func() {
						firstError = fmt.Errorf("verification worker %d record %d failed: %v", id, currentRecord, problem)
						cancel()
					})
				}
			}()
			verify := factory(id)
			for {
				select {
				case <-ctx.Done():
					return
				case record, ok := <-jobs:
					if !ok {
						return
					}
					if ctx.Err() != nil {
						return
					}
					currentRecord = record
					verify(record)
					completed.Add(1)
				}
			}
		}(worker)
	}
dispatch:
	for record := 0; record < records; record++ {
		select {
		case <-ctx.Done():
			break dispatch
		case jobs <- record:
		}
	}
	close(jobs)
	wg.Wait()
	if firstError != nil {
		return firstError
	}
	if completed.Load() != int64(records) {
		return fmt.Errorf("verification coverage mismatch: %d/%d", completed.Load(), records)
	}
	return nil
}
