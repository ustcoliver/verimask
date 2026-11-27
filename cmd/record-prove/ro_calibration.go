package main

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"math/big"
	"os"
	"path/filepath"
)

func checkROCalibrationPublic(pub []*big.Int, x prepared, request verimask.RoundRequest, c config) error {
	if len(pub) != 1+len(x.Leaves)+len(c.Roots) || pub[0].Cmp(request.Tau) != 0 {
		return fmt.Errorf("RO calibration public shape or challenge mismatch")
	}
	for j, leaf := range x.Leaves {
		h, err := verimask.Hash(verimask.TagSessionDigest, leaf.Hash, request.Tau)
		if err != nil {
			return err
		}
		if pub[1+j].Cmp(h) != 0 {
			return fmt.Errorf("RO calibration source digest mismatch")
		}
	}
	for j, root := range c.Roots {
		if pub[1+len(x.Leaves)+j].Cmp(root) != 0 {
			return fmt.Errorf("RO calibration root mismatch")
		}
	}
	return nil
}

// Calibration measures only RO generation. This separate public-key verifier
// checks every RO proof and its source/request/root binding, without CH proofs.
func verifyROCalibration(sel selection, setup, prep, out, planPath string, workers int) {
	var p batchPlan
	read(planPath, &p)
	c, err := configuration(sel)
	must(err)
	sh, err := shapes(c)
	must(err)
	var trusted verimask.RoundReceiverConfig
	read(filepath.Join(setup, "trusted/keys.json"), &trusted)
	index := map[int]item{}
	paths, err := filepath.Glob(filepath.Join(out, "worker-*.json"))
	must(err)
	for _, path := range paths {
		var w struct {
			Complete bool   `json:"complete"`
			Items    []item `json:"items"`
		}
		read(path, &w)
		if !w.Complete {
			panic("incomplete RO calibration worker")
		}
		for _, it := range w.Items {
			if _, exists := index[it.Record]; exists || it.Slot != -1 || it.Kind != "RO" ||
				it.Record < 0 || it.Record >= p.count() || it.Directory != filepath.Join("proofs", fmt.Sprintf("ro-%06d", it.Record)) {
				panic("invalid RO calibration task coverage")
			}
			index[it.Record] = it
		}
	}
	if len(index) != p.count() {
		panic("incomplete RO calibration coverage")
	}
	must(runRecordWorkers(p.count(), workers, func(int) func(int) {
		v, err := verimask.LoadPublicVerifier(filepath.Join(setup, "trusted/ro"), sh["ro"], trusted.RO)
		must(err)
		return func(record int) {
			it := index[record]
			proof, err := v.LoadProof(filepath.Join(out, it.Directory), it.Files)
			must(err)
			r, _ := p.requestForRecord(record)
			must(checkROCalibrationPublic(proof.Inputs(), loadInput(prep, record, sel), r, c))
		}
	}))
	v, err := verimask.LoadPublicVerifier(filepath.Join(setup, "trusted/ro"), sh["ro"], trusted.RO)
	must(err)
	first := index[0]
	proof, err := v.LoadProof(filepath.Join(out, first.Directory), first.Files)
	must(err)
	pub := proof.Inputs()
	r, _ := p.requestForRecord(0)
	x := loadInput(prep, 0, sel)
	bad := append([]*big.Int{}, pub...)
	bad[0] = new(big.Int).Add(pub[0], big.NewInt(1))
	if checkROCalibrationPublic(bad, x, r, c) == nil {
		panic("wrong challenge accepted")
	}
	bad = append([]*big.Int{}, pub...)
	bad[len(bad)-1] = new(big.Int).Add(pub[len(pub)-1], big.NewInt(1))
	if checkROCalibrationPublic(bad, x, r, c) == nil {
		panic("wrong roots accepted")
	}
	negative := map[string]bool{"wrong_challenge": true, "wrong_roots": true}
	for _, record := range []int{1, requestRecords} {
		if record >= p.count() {
			continue
		}
		r, _ := p.requestForRecord(record)
		if checkROCalibrationPublic(pub, loadInput(prep, record, sel), r, c) == nil {
			panic("cross record or request RO accepted")
		}
		name := "cross_record"
		if record == requestRecords {
			name = "cross_request"
		}
		negative[name] = true
	}
	dir := filepath.Join(out, "invalid-proof")
	must(os.Mkdir(dir, 0700))
	files := map[string]verimask.Artifact{}
	for _, name := range []string{"proof.bin", "public.bin"} {
		b, err := os.ReadFile(filepath.Join(out, first.Directory, name))
		must(err)
		if name == "proof.bin" {
			b[len(b)-1] ^= 1
		}
		must(os.WriteFile(filepath.Join(dir, name), b, 0600))
		h := sha256.Sum256(b)
		files[name] = verimask.Artifact{Bytes: int64(len(b)), SHA256: hex.EncodeToString(h[:])}
	}
	if _, err := v.LoadProof(dir, files); err == nil {
		panic("invalid RO proof accepted")
	}
	negative["invalid_proof"] = true
	write(filepath.Join(out, "verification.json"), map[string]any{"complete": true, "ro": p.count(), "ch": 0,
		"independent_vk_only": true, "source_request_root_checks": true, "negative_checks": negative,
		"record_workers": min(workers, p.count()), "calibration_only": true})
}
