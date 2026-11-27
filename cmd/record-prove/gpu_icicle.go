//go:build icicle

package main

import (
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"os"
	"runtime"
	"time"

	"github.com/consensys/gnark-crypto/ecc"
	"github.com/consensys/gnark/backend/accelerated/icicle"
	accelerated "github.com/consensys/gnark/backend/accelerated/icicle/groth16/bn254"
	csbn "github.com/consensys/gnark/constraint/bn254"
	"github.com/consensys/gnark/frontend"
	cr "github.com/ingonyama-zk/icicle-gnark/v3/wrappers/golang/runtime"
)

type gpuProver struct {
	pk     *accelerated.ProvingKey
	config *icicle.Config
	device cr.Device
}

func gpuError(e cr.EIcicleError) error {
	if e != cr.Success {
		return fmt.Errorf("ICICLE error %v", e)
	}
	return nil
}

// IsDeviceAvailable checks the backend type, not the ordinal. Probe the CUDA
// device count on one locked host thread before passing an ID to gnark.
func checkCUDADevice(device int) error {
	if device < 0 {
		return fmt.Errorf("CUDA device unavailable: negative device ID")
	}
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	original, e := cr.GetActiveDevice()
	if e != cr.Success {
		return gpuError(e)
	}
	probe := cr.CreateDevice("CUDA", 0)
	if !cr.IsDeviceAvailable(&probe) {
		return fmt.Errorf("CUDA device unavailable")
	}
	if e = cr.SetDevice(&probe); e != cr.Success {
		return fmt.Errorf("CUDA device unavailable: %w", gpuError(e))
	}
	defer cr.SetDevice(original)
	count, e := cr.GetDeviceCount()
	if e != cr.Success {
		return gpuError(e)
	}
	if device >= count {
		return fmt.Errorf("CUDA device unavailable: ID %d, visible device count %d", device, count)
	}
	return nil
}

func newGPU(s *verimask.Suite, path string, device int) (*gpuProver, error) {
	if e := gpuError(cr.LoadBackendFromEnvOrDefault()); e != nil {
		return nil, e
	}
	if e := checkCUDADevice(device); e != nil {
		return nil, e
	}
	d := cr.CreateDevice("CUDA", device)
	if !cr.IsDeviceAvailable(&d) {
		return nil, fmt.Errorf("CUDA device unavailable")
	}
	pk := &accelerated.ProvingKey{}
	f, e := os.Open(path)
	if e != nil {
		return nil, e
	}
	n, e := pk.ReadFrom(f)
	info, se := f.Stat()
	f.Close()
	if e != nil {
		return nil, e
	}
	if se != nil {
		return nil, se
	}
	if n != info.Size() {
		return nil, fmt.Errorf("unconsumed GPU key")
	}
	cfg, e := icicle.NewConfig(icicle.WithDeviceID(device), icicle.WithPinKeysToGPU(true))
	if e != nil {
		return nil, e
	}
	g := &gpuProver{pk: pk, config: cfg, device: d}
	done := make(chan error, 1)
	cr.RunOnDevice(&d, func(...any) {
		stream, ce := cr.CreateStream()
		if ce != cr.Success {
			done <- gpuError(ce)
			return
		}
		// WarmUpDevice reserves half of all free VRAM per process. Concurrent
		// resident workers instead use a bounded allocator warmup, then warm
		// the actual RO circuit before reaching the generation barrier.
		memory, we := cr.MallocAsync(64<<20, stream)
		if we == cr.Success {
			we = cr.FreeAsync(memory, stream)
		}
		sy := cr.SynchronizeStream(stream)
		de := cr.DestroyStream(stream)
		for _, v := range []cr.EIcicleError{we, sy, de} {
			if v != cr.Success {
				done <- gpuError(v)
				return
			}
		}
		done <- nil
	})
	if e = <-done; e != nil {
		return nil, e
	}
	return g, nil
}
func (g *gpuProver) prove(s *verimask.Suite, a frontend.Circuit, t *timing) (*verimask.Proof, error) {
	start := time.Now()
	w, e := frontend.NewWitness(a, ecc.BN254.ScalarField())
	if e != nil {
		return nil, e
	}
	pub, e := w.Public()
	if e != nil {
		return nil, e
	}
	t.WitnessNS = time.Since(start).Nanoseconds()
	start = time.Now()
	pr, e := accelerated.Prove(s.CS.(*csbn.R1CS), g.pk, w, g.config)
	t.ProveNS = time.Since(start).Nanoseconds()
	if e != nil {
		return nil, e
	}
	return &verimask.Proof{Backend: "groth16", G: pr, Full: w, Public: pub, ProveNS: t.ProveNS}, nil
}
func (g *gpuProver) sync() error {
	done := make(chan error, 1)
	cr.RunOnDevice(&g.device, func(...any) { done <- gpuError(cr.DeviceSynchronize()) })
	return <-done
}
func (g *gpuProver) close() {
	done := make(chan struct{})
	cr.RunOnDevice(&g.device, func(...any) {
		g.pk.FreeGPUResources()
		close(done)
	})
	<-done
}
