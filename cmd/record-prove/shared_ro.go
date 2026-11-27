package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// A queue belongs to one new attempt. Claims are never retried or reassigned:
// if any worker fails, the coordinator aborts the entire attempt.
type sharedROSpec struct {
	Records int `json:"records"`
	Chunk   int `json:"chunk"`
}
type roQueueMeta struct {
	Version int    `json:"version"`
	Records int    `json:"records"`
	PlanSHA string `json:"plan_sha256"`
}
type roClaim struct {
	Worker  int    `json:"worker"`
	Backend string `json:"backend"`
	First   int    `json:"first"`
	End     int    `json:"end"`
	UnixNS  int64  `json:"unix_ns"`
}
type roQueue struct {
	counter, journal *os.File
	records          int
}

func planDigest(path string) (string, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:]), nil
}
func initializeROQueue(out, plan string, records int) error {
	if records < 1 {
		return fmt.Errorf("invalid queue record count")
	}
	h, err := planDigest(plan)
	if err != nil {
		return err
	}
	meta, err := json.Marshal(roQueueMeta{1, records, h})
	if err != nil {
		return err
	}
	for _, entry := range []struct {
		name string
		data []byte
	}{
		{"ro-queue-meta.json", append(meta, '\n')},
		{"ro-queue-next.bin", make([]byte, 8)},
		{"ro-claims.jsonl", nil},
	} {
		f, err := os.OpenFile(filepath.Join(out, entry.name), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			return err
		}
		_, err = f.Write(entry.data)
		if err == nil {
			err = f.Sync()
		}
		ce := f.Close()
		if err != nil {
			return err
		}
		if ce != nil {
			return ce
		}
	}
	return nil
}
func openROQueue(out, plan string, records int) (*roQueue, error) {
	b, err := os.ReadFile(filepath.Join(out, "ro-queue-meta.json"))
	if err != nil {
		return nil, err
	}
	var meta roQueueMeta
	if err = json.Unmarshal(b, &meta); err != nil {
		return nil, err
	}
	h, err := planDigest(plan)
	if err != nil {
		return nil, err
	}
	if meta.Version != 1 || meta.Records != records || meta.PlanSHA != h {
		return nil, fmt.Errorf("RO queue belongs to a different plan or record count")
	}
	counter, err := os.OpenFile(filepath.Join(out, "ro-queue-next.bin"), os.O_RDWR, 0)
	if err != nil {
		return nil, err
	}
	info, err := counter.Stat()
	if err != nil || info.Size() != 8 {
		counter.Close()
		return nil, fmt.Errorf("invalid RO queue counter")
	}
	journal, err := os.OpenFile(filepath.Join(out, "ro-claims.jsonl"), os.O_WRONLY|os.O_APPEND, 0)
	if err != nil {
		counter.Close()
		return nil, err
	}
	return &roQueue{counter, journal, records}, nil
}
func (q *roQueue) close() { q.counter.Close(); q.journal.Close() }
func (q *roQueue) claim(worker int, backend string, chunk int) (int, int, error) {
	if worker < 0 || chunk < 1 || chunk > 32 || (backend != "cpu" && backend != "gpu") {
		return 0, 0, fmt.Errorf("invalid RO claim")
	}
	if err := syscall.Flock(int(q.counter.Fd()), syscall.LOCK_EX); err != nil {
		return 0, 0, err
	}
	defer syscall.Flock(int(q.counter.Fd()), syscall.LOCK_UN)
	var buf [8]byte
	if _, err := q.counter.ReadAt(buf[:], 0); err != nil {
		return 0, 0, err
	}
	next := binary.LittleEndian.Uint64(buf[:])
	if next > uint64(q.records) {
		return 0, 0, fmt.Errorf("RO queue counter outside record range")
	}
	first := int(next)
	if first == q.records {
		return first, first, nil
	}
	end := min(q.records, first+chunk)
	line, err := json.Marshal(roClaim{worker, backend, first, end, time.Now().UnixNano()})
	if err != nil {
		return 0, 0, err
	}
	// One lock covers the ledger and counter. A crash aborts this attempt;
	// independent full coverage checks reject incomplete or duplicate claims.
	if _, err = q.journal.Write(append(line, '\n')); err != nil {
		return 0, 0, err
	}
	binary.LittleEndian.PutUint64(buf[:], uint64(end))
	if _, err = q.counter.WriteAt(buf[:], 0); err != nil {
		return 0, 0, err
	}
	return first, end, nil
}
