export GOTOOLCHAIN := go1.26.8
export GOAMD64 := v1
export CGO_ENABLED := 0
PYTHON ?= python
OUT ?= results

.PHONY: build test audit paper protocol benchmark batch gas performance
build:
	go build ./...
	go vet ./...

test:
	go test -count=1 ./...
	VERIMASK_TEST_BACKEND=r1cs go test -count=1 ./circuits ./payment
	$(PYTHON) -m unittest discover -s experiments/tests

audit:
	$(PYTHON) scripts/audit_repository.py

paper:
	$(PYTHON) scripts/reproduce.py --out $(OUT)/paper

protocol:
	$(PYTHON) scripts/run_protocol.py --out $(OUT)/protocol

benchmark:
	$(PYTHON) experiments/benchmark.py --out $(OUT)/proofs

batch:
	$(PYTHON) experiments/batch.py --out $(OUT)/records

gas:
	$(PYTHON) scripts/run_experiments.py gas --out $(OUT)/gas --plots

performance:
	$(PYTHON) scripts/run_experiments.py performance --out $(OUT)/performance
