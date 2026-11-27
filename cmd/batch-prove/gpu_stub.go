//go:build !icicle

package main

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	verimask "github.com/ustcoliver/verimask/circuits"
)

type gpuProver struct{}

func newGPU(*verimask.Suite, string, int) (*gpuProver, error) {
	return nil, fmt.Errorf("binary built without icicle; GPU fallback forbidden")
}
func (*gpuProver) prove(*verimask.Suite, frontend.Circuit, *timing) (*verimask.Proof, error) {
	return nil, fmt.Errorf("GPU unavailable")
}
func (*gpuProver) sync() error { return nil }
func (*gpuProver) close()      {}
