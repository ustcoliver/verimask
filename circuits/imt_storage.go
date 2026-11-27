package verimask

import (
	"crypto/sha256"
	"encoding/gob"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math/big"
	"os"
	"path/filepath"
	"reflect"
)

// This format is seller-side state, including values, salts and paths. It must
// never be sent as a public proof or interpreted as an authenticated DC snapshot.
const batchStorageVersion = 1

type storedTree struct {
	Depth    int
	Tag      uint64
	Levels   []map[int]*big.Int
	Defaults []*big.Int
	Root     *big.Int
}

type storedRecord struct {
	ID     uint64
	Leaves []Leaf
	Tree   storedTree
}

type storedDataset struct {
	ID                        uint64
	Attributes                []Leaf
	Records                   []storedRecord
	AttributeTree, RecordTree storedTree
	AttributePadding          Path
	AttributeRoot, Root       *big.Int
}

type storedBatch struct {
	Version   int
	Schema    Schema
	Datasets  []storedDataset
	Aggregate storedTree
	Padding   Path
	Root      *big.Int
}

type BatchMetadata struct {
	Version int      `json:"version"`
	Schema  Schema   `json:"schema"`
	Root    string   `json:"root"`
	Data    Artifact `json:"data"`
}

func storeTree(t *sparseTree) storedTree {
	return storedTree{t.depth, t.tag, t.levels, t.defaults, t.root}
}

func restoreTree(t storedTree) (*sparseTree, error) {
	if t.Depth < 0 || t.Depth > 20 || len(t.Levels) != t.Depth+1 || len(t.Defaults) != t.Depth+1 || t.Root == nil {
		return nil, fmt.Errorf("invalid stored sparse tree")
	}
	for i, level := range t.Levels {
		if level == nil || t.Defaults[i] == nil {
			return nil, fmt.Errorf("missing sparse tree level")
		}
		for position, value := range level {
			if position < 0 || position >= 1<<(t.Depth-i) {
				return nil, fmt.Errorf("stored tree index exceeds capacity")
			}
			if _, err := canonicalVariable(value); err != nil {
				return nil, err
			}
		}
		if _, err := canonicalVariable(t.Defaults[i]); err != nil {
			return nil, err
		}
	}
	out := &sparseTree{t.Depth, t.Tag, t.Levels, t.Defaults, t.Root}
	if out.at(t.Depth, 0).Cmp(t.Root) != 0 {
		return nil, fmt.Errorf("stored root differs from top level")
	}
	return out, nil
}

func streamedArtifact(path string) (Artifact, error) {
	f, err := os.Open(path)
	if err != nil {
		return Artifact{}, err
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(h, f)
	return Artifact{Bytes: n, SHA256: hex.EncodeToString(h.Sum(nil))}, err
}

func (b *Batch) Save(directory string) (*BatchMetadata, error) {
	if b != nil && b.datasetPositions != nil {
		return nil, fmt.Errorf("cannot save a partial batch as a complete batch")
	}
	if b == nil || b.Root == nil {
		return nil, fmt.Errorf("nil batch")
	}
	if err := b.Schema.Validate(); err != nil {
		return nil, err
	}
	if err := os.Mkdir(directory, 0700); err != nil {
		return nil, err
	}
	x := storedBatch{Version: batchStorageVersion, Schema: b.Schema, Aggregate: storeTree(b.aggregate), Padding: b.padding, Root: b.Root}
	for _, d := range b.datasets {
		s := storedDataset{ID: d.id, Attributes: d.attributes, AttributeTree: storeTree(d.attributeTree), RecordTree: storeTree(d.recordTree), AttributePadding: d.attributePadding, AttributeRoot: d.attributeRoot, Root: d.root}
		for _, r := range d.records {
			s.Records = append(s.Records, storedRecord{r.id, r.leaves, storeTree(r.tree)})
		}
		x.Datasets = append(x.Datasets, s)
	}
	path := filepath.Join(directory, "batch.gob")
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return nil, err
	}
	err = gob.NewEncoder(f).Encode(x)
	closeErr := f.Close()
	if err != nil {
		return nil, err
	}
	if closeErr != nil {
		return nil, closeErr
	}
	a, err := streamedArtifact(path)
	if err != nil {
		return nil, err
	}
	m := &BatchMetadata{batchStorageVersion, b.Schema, b.Root.String(), a}
	raw, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return nil, err
	}
	return m, os.WriteFile(filepath.Join(directory, "metadata.json"), append(raw, '\n'), 0600)
}

// LoadBatch checks a caller-pinned artifact and schema. The pin is private local
// provenance, not a proof of the root's authenticity. RO verification still uses
// an independently agreed root list and key.
func LoadBatch(directory string, expected BatchMetadata) (*Batch, error) {
	actual, err := streamedArtifact(filepath.Join(directory, "batch.gob"))
	if err != nil {
		return nil, err
	}
	if expected.Version != batchStorageVersion || actual != expected.Data {
		return nil, fmt.Errorf("batch version or digest mismatch")
	}
	f, err := os.Open(filepath.Join(directory, "batch.gob"))
	if err != nil {
		return nil, err
	}
	defer f.Close()
	decoder := gob.NewDecoder(f)
	var x storedBatch
	if err := decoder.Decode(&x); err != nil {
		return nil, err
	}
	var extra storedBatch
	if err := decoder.Decode(&extra); err != io.EOF {
		return nil, fmt.Errorf("trailing batch data")
	}
	if x.Version != batchStorageVersion || x.Root == nil || x.Root.String() != expected.Root || !reflect.DeepEqual(x.Schema, expected.Schema) {
		return nil, fmt.Errorf("stored batch differs from pinned metadata")
	}
	if err := x.Schema.Validate(); err != nil {
		return nil, err
	}
	cfg := x.Schema.Config
	if x.Aggregate.Depth != cfg.AggregateDepth || x.Aggregate.Tag != TagAggregate || len(x.Padding.Siblings) != cfg.PaddingDepth() {
		return nil, fmt.Errorf("stored aggregate configuration")
	}
	if root, err := x.Padding.Root(TagPadding, x.Aggregate.Root); err != nil || root.Cmp(x.Root) != 0 {
		return nil, fmt.Errorf("stored top padding/root")
	}
	b := &Batch{Schema: x.Schema, padding: x.Padding, Root: x.Root}
	b.aggregate, err = restoreTree(x.Aggregate)
	if err != nil {
		return nil, err
	}
	if len(x.Datasets) == 0 || len(x.Datasets) > 1<<b.Schema.Config.AggregateDepth {
		return nil, fmt.Errorf("stored dataset count")
	}
	for i, d := range x.Datasets {
		if i > 0 && d.ID <= x.Datasets[i-1].ID || len(d.Attributes) != len(b.Schema.Attributes) || len(d.Records) > 1<<b.Schema.Config.RecordDepth {
			return nil, fmt.Errorf("stored dataset shape")
		}
		if d.AttributeTree.Depth != cfg.AttributeDepth || d.AttributeTree.Tag != TagAttributes || d.RecordTree.Depth != cfg.RecordDepth || d.RecordTree.Tag != TagRecords || d.Root == nil || d.AttributeRoot == nil || len(d.AttributePadding.Siblings) != cfg.AttributePaddingDepth() {
			return nil, fmt.Errorf("stored dataset configuration")
		}
		out := builtDataset{id: d.ID, attributes: d.Attributes, attributePadding: d.AttributePadding, attributeRoot: d.AttributeRoot, root: d.Root}
		out.attributeTree, err = restoreTree(d.AttributeTree)
		if err != nil {
			return nil, err
		}
		out.recordTree, err = restoreTree(d.RecordTree)
		if err != nil {
			return nil, err
		}
		for j, r := range d.Records {
			if j > 0 && r.ID <= d.Records[j-1].ID || len(r.Leaves) != len(b.Schema.Fields) {
				return nil, fmt.Errorf("stored record shape")
			}
			if r.Tree.Depth != cfg.FieldDepth || r.Tree.Tag != TagFields {
				return nil, fmt.Errorf("stored field tree configuration")
			}
			tree, err := restoreTree(r.Tree)
			if err != nil {
				return nil, err
			}
			out.records = append(out.records, builtRecord{r.ID, r.Leaves, tree})
		}
		b.datasets = append(b.datasets, out)
	}
	return b, nil
}

type BatchStats struct {
	Datasets        int `json:"datasets"`
	Records         int `json:"records"`
	FieldLeaves     int `json:"field_leaves"`
	AttributeLeaves int `json:"attribute_leaves"`
	StoredNodes     int `json:"stored_sparse_nodes"`
	DefaultNodes    int `json:"default_nodes"`
	PaddingNodes    int `json:"padding_nodes"`
}

func (b *Batch) Stats() BatchStats {
	s := BatchStats{Datasets: len(b.datasets), PaddingNodes: len(b.padding.Siblings)}
	count := func(t *sparseTree) {
		for _, level := range t.levels {
			s.StoredNodes += len(level)
		}
		s.DefaultNodes += len(t.defaults)
	}
	count(b.aggregate)
	for _, d := range b.datasets {
		s.AttributeLeaves += len(d.attributes)
		s.Records += len(d.records)
		s.PaddingNodes += len(d.attributePadding.Siblings)
		count(d.attributeTree)
		count(d.recordTree)
		for _, r := range d.records {
			s.FieldLeaves += len(r.leaves)
			count(r.tree)
		}
	}
	return s
}

// VerifyRecord checks sampled native paths and leaf hashes after persistence.
// It is a construction check and cannot replace the zero-knowledge proof.
func (b *Batch) VerifyRecord(dataset, record int) error {
	if b == nil || dataset < 0 || dataset >= len(b.datasets) {
		return fmt.Errorf("dataset index")
	}
	d := b.datasets[dataset]
	if record < 0 || record >= len(d.records) {
		return fmt.Errorf("record index")
	}
	r := d.records[record]
	for j, leaf := range r.leaves {
		if leaf.Object != b.Schema.Fields[j] || leaf.DatasetID != d.id || leaf.RecordID != r.id {
			return fmt.Errorf("field leaf metadata")
		}
		h, err := LeafHash(b.Schema.Config.Schema, d.id, r.id, leaf.Object, leaf.Value, leaf.Salt)
		if err != nil || h.Cmp(leaf.Hash) != 0 {
			return fmt.Errorf("field leaf hash")
		}
		root, err := r.tree.path(j).Root(TagFields, h)
		if err != nil || root.Cmp(r.tree.root) != 0 {
			return fmt.Errorf("field path")
		}
	}
	for j, leaf := range d.attributes {
		if leaf.Object != b.Schema.Attributes[j] || leaf.DatasetID != d.id || leaf.RecordID != 0 {
			return fmt.Errorf("attribute leaf metadata")
		}
		h, err := LeafHash(b.Schema.Config.Schema, d.id, 0, leaf.Object, leaf.Value, leaf.Salt)
		if err != nil || h.Cmp(leaf.Hash) != 0 {
			return fmt.Errorf("attribute leaf hash")
		}
		root, err := d.attributeTree.path(j).Root(TagAttributes, h)
		if err != nil || root.Cmp(d.attributeTree.root) != 0 {
			return fmt.Errorf("attribute path")
		}
	}
	attr, err := d.attributePadding.Root(TagAttributePadding, d.attributeTree.root)
	if err != nil || attr.Cmp(d.attributeRoot) != 0 {
		return fmt.Errorf("attribute padding")
	}
	recordRoot, err := d.recordTree.path(record).Root(TagRecords, r.tree.root)
	if err != nil || recordRoot.Cmp(d.recordTree.root) != 0 {
		return fmt.Errorf("record path")
	}
	datasetRoot, err := Hash(TagDataset, Int(b.Schema.Config.Schema), Int(d.id), attr, recordRoot)
	if err != nil || datasetRoot.Cmp(d.root) != 0 {
		return fmt.Errorf("dataset root")
	}
	root, err := b.aggregate.path(b.datasetPosition(dataset)).Root(TagAggregate, datasetRoot)
	if err != nil || root.Cmp(b.aggregate.root) != 0 {
		return fmt.Errorf("aggregate path")
	}
	root, err = b.padding.Root(TagPadding, root)
	if err != nil || root.Cmp(b.Root) != 0 {
		return fmt.Errorf("top padding")
	}
	return nil
}
