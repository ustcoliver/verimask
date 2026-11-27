package main

import (
	"encoding/binary"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func queueFixture(t *testing.T, records int) (string, string) {
	t.Helper()
	out := t.TempDir()
	plan := filepath.Join(out, "plan.json")
	if err := os.WriteFile(plan, []byte("frozen-plan"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := initializeROQueue(out, plan, records); err != nil {
		t.Fatal(err)
	}
	return out, plan
}
func TestROQueueCrossProcessCoverage(t *testing.T) {
	if os.Getenv("VED_QUEUE_CHILD") != "" {
		out, plan := os.Getenv("VED_QUEUE_DIR"), os.Getenv("VED_QUEUE_PLAN")
		q, err := openROQueue(out, plan, 1025)
		if err != nil {
			t.Fatal(err)
		}
		defer q.close()
		for {
			first, end, err := q.claim(os.Getpid(), "cpu", 3)
			if err != nil {
				t.Fatal(err)
			}
			if first == end {
				break
			}
		}
		return
	}
	out, plan := queueFixture(t, 1025)
	var wg sync.WaitGroup
	errors := make(chan string, 8)
	for worker := 0; worker < 8; worker++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			cmd := exec.Command(os.Args[0], "-test.run=^TestROQueueCrossProcessCoverage$")
			cmd.Env = append(os.Environ(), "VED_QUEUE_CHILD=1", "VED_QUEUE_DIR="+out, "VED_QUEUE_PLAN="+plan)
			if b, err := cmd.CombinedOutput(); err != nil {
				errors <- string(b) + err.Error()
			}
		}()
	}
	wg.Wait()
	close(errors)
	for err := range errors {
		t.Fatal(err)
	}
	b, err := os.ReadFile(filepath.Join(out, "ro-queue-next.bin"))
	if err != nil || binary.LittleEndian.Uint64(b) != 1025 {
		t.Fatalf("counter: %v", err)
	}
	var claims []roClaim
	data, _ := os.ReadFile(filepath.Join(out, "ro-claims.jsonl"))
	for _, line := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		var claim roClaim
		if err := json.Unmarshal([]byte(line), &claim); err != nil {
			t.Fatal(err)
		}
		claims = append(claims, claim)
	}
	next := 0
	for _, claim := range claims {
		if claim.First != next || claim.End <= claim.First || claim.End > 1025 {
			t.Fatal("overlapping or missing claim")
		}
		next = claim.End
	}
	if next != 1025 {
		t.Fatal("incomplete ledger")
	}
}
func TestROQueueRejectsWrongPlanAndCorruption(t *testing.T) {
	out, plan := queueFixture(t, 5)
	if initializeROQueue(out, plan, 5) == nil {
		t.Fatal("queue overwritten")
	}
	if _, err := openROQueue(out, plan, 6); err == nil {
		t.Fatal("wrong count accepted")
	}
	q, err := openROQueue(out, plan, 5)
	if err != nil {
		t.Fatal(err)
	}
	defer q.close()
	if _, _, err := q.claim(0, "gpu", 0); err == nil {
		t.Fatal("zero claim accepted")
	}
	var bad [8]byte
	binary.LittleEndian.PutUint64(bad[:], 6)
	if _, err := q.counter.WriteAt(bad[:], 0); err != nil {
		t.Fatal(err)
	}
	if _, _, err := q.claim(0, "gpu", 4); err == nil {
		t.Fatal("corrupt counter accepted")
	}
	if err := os.WriteFile(plan, []byte("other-plan"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := openROQueue(out, plan, 5); err == nil {
		t.Fatal("wrong plan accepted")
	}
}

func TestSharedGPUPreloadsOneWarmupRecordOnly(t *testing.T) {
	tasks := make([]task, 100000)
	for record := range tasks {
		tasks[record] = task{record, -1}
	}
	sp := spec{GPU: true, Tasks: tasks, SharedRO: &sharedROSpec{Records: 100000, Chunk: 4}}
	loads := 0
	needed, inputs := preloadWorker(sp, func(int) prepared { loads++; return prepared{} })
	if loads != 1 || len(inputs) != 1 || len(needed) != 1 || !needed["ro"] {
		t.Fatalf("unexpected GPU input replication: loads=%d cache=%d", loads, len(inputs))
	}
	sp.GPU = false
	sp.Tasks = tasks[:4]
	_, inputs = preloadWorker(sp, func(int) prepared { return prepared{} })
	if len(inputs) != 4 {
		t.Fatal("CPU input preload changed")
	}
}

func TestFailureContextIsDurablyRecorded(t *testing.T) {
	out := t.TempDir()
	previous := failurePhase
	defer func() { failurePhase = previous }()
	failurePhase = "test-invalid-input"
	reportFailure("selection hash mismatch", "worker", out)
	paths, err := filepath.Glob(filepath.Join(out, "failure-worker-*.json"))
	if err != nil || len(paths) != 1 {
		t.Fatalf("missing failure file: %v %v", paths, err)
	}
	data, err := os.ReadFile(paths[0])
	if err != nil {
		t.Fatal(err)
	}
	var value map[string]any
	if err := json.Unmarshal(data, &value); err != nil {
		t.Fatal(err)
	}
	if value["phase"] != failurePhase || value["error"] != "selection hash mismatch" || value["argv"] == nil || value["inputs"] == nil {
		t.Fatalf("missing failure context: %v", value)
	}
	paths, _ = filepath.Glob(filepath.Join(out, "*.tmp"))
	if len(paths) != 0 {
		t.Fatal("temporary state not removed")
	}
}
