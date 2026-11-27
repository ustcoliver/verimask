package verimask

import (
	"encoding/gob"
	"encoding/json"
	"fmt"
	"io"
	"math/big"
	"os"
	"path/filepath"
	"reflect"
)

// DatasetCache pins a private one-dataset cache. Its auxiliary wrapper root is
// not registered; Root is the actual dataset root used by the monthly IMT.
type DatasetCache struct {
	ID        uint64        `json:"id"`
	Root      string        `json:"root"`
	Records   int           `json:"records"`
	Directory string        `json:"directory"`
	Batch     BatchMetadata `json:"batch"`
}

type PartitionMetadata struct {
	Version  int            `json:"version"`
	Schema   Schema         `json:"schema"`
	Root     string         `json:"root"`
	Datasets []DatasetCache `json:"datasets"`
	Data     Artifact       `json:"data"`
}

type partitionState struct {
	Version   int
	Schema    Schema
	Datasets  []DatasetCache
	Aggregate storedTree
	Padding   Path
	Root      *big.Int
}

func FinalizePartition(directory string, schema Schema, refs []DatasetCache) (*PartitionMetadata, error) {
	if err := schema.Validate(); err != nil {
		return nil, err
	}
	if len(refs) == 0 || len(refs) > 1<<schema.Config.AggregateDepth {
		return nil, fmt.Errorf("partition capacity")
	}
	roots := make([]*big.Int, len(refs))
	for i, r := range refs {
		if i > 0 && r.ID <= refs[i-1].ID || !reflect.DeepEqual(r.Batch.Schema, schema) || r.Records <= 0 || r.Records > 1<<schema.Config.RecordDepth || !filepath.IsLocal(r.Directory) {
			return nil, fmt.Errorf("partition reference shape/configuration")
		}
		n, ok := new(big.Int).SetString(r.Root, 10)
		if !ok {
			return nil, fmt.Errorf("invalid dataset root")
		}
		if _, err := canonicalVariable(n); err != nil {
			return nil, err
		}
		roots[i] = n
	}
	empty, err := Hash(TagEmpty, Int(schema.Config.Schema), Int(TagAggregate))
	if err != nil {
		return nil, err
	}
	aggregate, err := newSparseTree(TagAggregate, schema.Config.AggregateDepth, roots, empty)
	if err != nil {
		return nil, err
	}
	padding, err := randomPadding(schema.Config.PaddingDepth())
	if err != nil {
		return nil, err
	}
	root, err := padding.Root(TagPadding, aggregate.root)
	if err != nil {
		return nil, err
	}
	if err = os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(filepath.Join(directory, "partition.gob"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return nil, err
	}
	err = gob.NewEncoder(f).Encode(partitionState{1, schema, refs, storeTree(aggregate), padding, root})
	closeErr := f.Close()
	if err != nil {
		return nil, err
	}
	if closeErr != nil {
		return nil, closeErr
	}
	a, err := streamedArtifact(filepath.Join(directory, "partition.gob"))
	if err != nil {
		return nil, err
	}
	m := &PartitionMetadata{1, schema, root.String(), refs, a}
	raw, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return nil, err
	}
	return m, os.WriteFile(filepath.Join(directory, "metadata.json"), append(raw, '\n'), 0600)
}

// LoadPartitionDataset retains one resident dataset but keeps its original
// aggregate position and the complete month's root/path. The pin is local
// provenance; authenticating the root list remains the request's responsibility.
func LoadPartitionDataset(rootDirectory, monthDirectory string, expected PartitionMetadata, index int) (*Batch, error) {
	if expected.Version != 1 || index < 0 || index >= len(expected.Datasets) {
		return nil, fmt.Errorf("partition version/index")
	}
	a, err := streamedArtifact(filepath.Join(monthDirectory, "partition.gob"))
	if err != nil {
		return nil, err
	}
	if a != expected.Data {
		return nil, fmt.Errorf("partition digest mismatch")
	}
	f, err := os.Open(filepath.Join(monthDirectory, "partition.gob"))
	if err != nil {
		return nil, err
	}
	defer f.Close()
	decoder := gob.NewDecoder(f)
	var x partitionState
	if err = decoder.Decode(&x); err != nil {
		return nil, err
	}
	var extra partitionState
	if decoder.Decode(&extra) != io.EOF {
		return nil, fmt.Errorf("trailing partition data")
	}
	if x.Version != 1 || x.Root == nil || x.Root.String() != expected.Root || !reflect.DeepEqual(x.Schema, expected.Schema) || !reflect.DeepEqual(x.Datasets, expected.Datasets) {
		return nil, fmt.Errorf("partition metadata mismatch")
	}
	if err = x.Schema.Validate(); err != nil {
		return nil, err
	}
	if x.Aggregate.Depth != x.Schema.Config.AggregateDepth || x.Aggregate.Tag != TagAggregate || len(x.Padding.Siblings) != x.Schema.Config.PaddingDepth() {
		return nil, fmt.Errorf("partition tree configuration")
	}
	tree, err := restoreTree(x.Aggregate)
	if err != nil {
		return nil, err
	}
	root, err := x.Padding.Root(TagPadding, tree.root)
	if err != nil || root.Cmp(x.Root) != 0 {
		return nil, fmt.Errorf("partition top root")
	}
	for i, r := range x.Datasets {
		if i > 0 && r.ID <= x.Datasets[i-1].ID {
			return nil, fmt.Errorf("partition dataset order")
		}
		n, ok := new(big.Int).SetString(r.Root, 10)
		if !ok || n.Cmp(tree.at(0, i)) != 0 {
			return nil, fmt.Errorf("partition dataset root")
		}
	}
	r := x.Datasets[index]
	if !filepath.IsLocal(r.Directory) {
		return nil, fmt.Errorf("cache directory")
	}
	b, err := LoadBatch(filepath.Join(rootDirectory, r.Directory), r.Batch)
	if err != nil {
		return nil, err
	}
	if len(b.datasets) != 1 || b.datasets[0].id != r.ID || b.datasets[0].root.String() != r.Root || len(b.datasets[0].records) != r.Records || !reflect.DeepEqual(b.Schema, x.Schema) {
		return nil, fmt.Errorf("dataset cache differs from month")
	}
	b.aggregate = tree
	b.padding = x.Padding
	b.Root = x.Root
	b.datasetPositions = []int{index}
	return b, nil
}

// VerifyPartition checks the persisted aggregate path of every dataset root.
// It also reads a pinned cache to check the header's restore/position binding.
func VerifyPartition(rootDirectory, monthDirectory string, expected PartitionMetadata) error {
	b, err := LoadPartitionDataset(rootDirectory, monthDirectory, expected, 0)
	if err != nil {
		return err
	}
	if len(b.aggregate.levels[0]) != len(expected.Datasets) {
		return fmt.Errorf("aggregate population differs")
	}
	for i, r := range expected.Datasets {
		n, ok := new(big.Int).SetString(r.Root, 10)
		if !ok {
			return fmt.Errorf("dataset root")
		}
		root, err := b.aggregate.path(i).Root(TagAggregate, n)
		if err != nil {
			return err
		}
		root, err = b.padding.Root(TagPadding, root)
		if err != nil || root.Cmp(b.Root) != 0 {
			return fmt.Errorf("monthly aggregate path")
		}
	}
	return nil
}
