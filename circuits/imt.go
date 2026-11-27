package verimask

import (
	"fmt"
	"math/big"
	"time"
)

type IMTConfig struct {
	Schema         uint64 `json:"schema"`
	FieldDepth     int    `json:"field_depth"`
	RecordDepth    int    `json:"record_depth"`
	AttributeDepth int    `json:"attribute_depth"`
	AggregateDepth int    `json:"aggregate_depth"`
	DMax           int    `json:"d_max"`
}

func (c IMTConfig) Validate() error {
	if c.DMax < 1 || c.DMax > 64 {
		return fmt.Errorf("d_max must be 1..64")
	}
	for _, d := range []int{c.FieldDepth, c.RecordDepth, c.AttributeDepth, c.AggregateDepth} {
		if d < 0 || d > 20 {
			return fmt.Errorf("component depth must be 0..20")
		}
	}
	if c.AttributeDepth > c.FieldDepth+c.RecordDepth {
		return fmt.Errorf("attribute path exceeds dataset interface")
	}
	minimum := c.FieldDepth + c.RecordDepth + 1 + c.AggregateDepth
	if c.DMax < minimum {
		return fmt.Errorf("d_max must be at least %d for the configured tree depths", minimum)
	}
	return nil
}
func (c IMTConfig) PaddingDepth() int {
	return c.DMax - c.FieldDepth - c.RecordDepth - 1 - c.AggregateDepth
}
func (c IMTConfig) AttributePaddingDepth() int {
	return c.FieldDepth + c.RecordDepth - c.AttributeDepth
}

type Path struct {
	Siblings   []*big.Int
	Directions []uint8
}

func (p Path) Root(tag uint64, start *big.Int) (*big.Int, error) {
	if len(p.Siblings) != len(p.Directions) {
		return nil, fmt.Errorf("path length mismatch")
	}
	if _, err := canonicalVariable(start); err != nil {
		return nil, err
	}
	current := start
	for level, sibling := range p.Siblings {
		if p.Directions[level] > 1 || sibling == nil {
			return nil, fmt.Errorf("invalid path direction/sibling")
		}
		if _, err := canonicalVariable(sibling); err != nil {
			return nil, err
		}
		if p.Directions[level] == 0 {
			current = nodeHash(tag, level, current, sibling)
		} else {
			current = nodeHash(tag, level, sibling, current)
		}
	}
	return current, nil
}

// Sparse storage materializes populated paths only. Increasing DMax adds a
// padding path, not 2^DMax randomly generated records.
type sparseTree struct {
	depth    int
	tag      uint64
	levels   []map[int]*big.Int
	defaults []*big.Int
	root     *big.Int
}

func newSparseTree(tag uint64, depth int, leaves []*big.Int, empty *big.Int) (*sparseTree, error) {
	if depth < 0 || depth > 20 || len(leaves) > 1<<depth {
		return nil, fmt.Errorf("tree capacity exceeded")
	}
	t := &sparseTree{depth: depth, tag: tag, levels: make([]map[int]*big.Int, depth+1), defaults: []*big.Int{empty}}
	t.levels[0] = map[int]*big.Int{}
	for j, v := range leaves {
		t.levels[0][j] = v
	}
	for level := 0; level < depth; level++ {
		t.defaults = append(t.defaults, nodeHash(tag, level, t.defaults[level], t.defaults[level]))
		next := map[int]*big.Int{}
		parents := map[int]bool{}
		for j := range t.levels[level] {
			parents[j/2] = true
		}
		for j := range parents {
			l := t.at(level, 2*j)
			r := t.at(level, 2*j+1)
			next[j] = nodeHash(tag, level, l, r)
		}
		t.levels[level+1] = next
	}
	t.root = t.at(depth, 0)
	return t, nil
}
func (t *sparseTree) at(level, index int) *big.Int {
	if v, ok := t.levels[level][index]; ok {
		return v
	}
	return t.defaults[level]
}
func (t *sparseTree) path(index int) Path {
	p := Path{}
	for level := 0; level < t.depth; level++ {
		p.Siblings = append(p.Siblings, t.at(level, index^1))
		p.Directions = append(p.Directions, uint8(index&1))
		index >>= 1
	}
	return p
}
func randomPadding(depth int) (Path, error) {
	return paddingWithBlind(depth, RandomBlind)
}
func paddingWithBlind(depth int, blind func() (*big.Int, error)) (Path, error) {
	p := Path{}
	for j := 0; j < depth; j++ {
		salt, err := blind()
		if err != nil {
			return Path{}, err
		}
		p.Siblings = append(p.Siblings, salt)
		p.Directions = append(p.Directions, uint8(salt.Bit(0)))
	}
	return p, nil
}

type Record struct {
	ID     uint64
	Values []Value
}
type Dataset struct {
	ID         uint64
	Attributes []Value
	Records    []Record
}
type Schema struct {
	Config             IMTConfig
	Fields, Attributes []Object
}

func (s Schema) Validate() error {
	if err := s.Config.Validate(); err != nil {
		return err
	}
	for _, group := range []struct {
		objects  []Object
		kind     Kind
		capacity int
	}{{s.Fields, Field, 1 << s.Config.FieldDepth}, {s.Attributes, Attribute, 1 << s.Config.AttributeDepth}} {
		if len(group.objects) > group.capacity {
			return fmt.Errorf("schema capacity exceeded")
		}
		for j, o := range group.objects {
			if err := o.Validate(); err != nil {
				return err
			}
			if o.Kind != group.kind || o.Position != j || j > 0 && o.ID <= group.objects[j-1].ID {
				return fmt.Errorf("schema objects must have sorted IDs and consecutive positions")
			}
		}
	}
	return nil
}

type Leaf struct {
	Object              Object
	DatasetID, RecordID uint64
	Value               Value
	Salt, Hash          *big.Int
}
type builtRecord struct {
	id     uint64
	leaves []Leaf
	tree   *sparseTree
}
type builtDataset struct {
	id                        uint64
	attributes                []Leaf
	records                   []builtRecord
	attributeTree, recordTree *sparseTree
	attributePadding          Path
	attributeRoot, root       *big.Int
}
type Batch struct {
	Schema    Schema
	datasets  []builtDataset
	aggregate *sparseTree
	padding   Path
	Root      *big.Int
	// Non-nil only for a subset restored against a complete aggregate tree.
	datasetPositions []int
}

func (b *Batch) datasetPosition(index int) int {
	if b.datasetPositions != nil {
		return b.datasetPositions[index]
	}
	return index
}

// DatasetRoot is the dataset interface root, not the batch aggregate root.
func (b *Batch) DatasetRoot(index int) (*big.Int, error) {
	if b == nil || index < 0 || index >= len(b.datasets) {
		return nil, fmt.Errorf("dataset index")
	}
	return new(big.Int).Set(b.datasets[index].root), nil
}

func BuildBatch(s Schema, datasets []Dataset) (*Batch, error) {
	return buildBatchWithBlind(s, datasets, RandomBlind)
}

// BuildMetrics separates leaf encoding/salting/hashing from the remaining
// construction and validation work. It does not include disk serialization.
type BuildMetrics struct {
	TotalNS         int64 `json:"total_ns"`
	AttributeLeafNS int64 `json:"attribute_leaf_ns"`
	FieldLeafNS     int64 `json:"field_leaf_ns"`
	RemainingNS     int64 `json:"structure_and_validation_ns"`
}

func BuildBatchMeasured(s Schema, datasets []Dataset) (*Batch, BuildMetrics, error) {
	m := BuildMetrics{}
	start := time.Now()
	b, err := buildBatchCore(s, datasets, RandomBlind, &m)
	m.TotalNS = time.Since(start).Nanoseconds()
	m.RemainingNS = m.TotalNS - m.AttributeLeafNS - m.FieldLeafNS
	return b, m, err
}

// The protocol fixture can reproduce one artificial batch across live sessions.
// Normal callers continue to draw all leaf/padding values from crypto/rand.
func buildBatchWithBlind(s Schema, datasets []Dataset, blind func() (*big.Int, error)) (*Batch, error) {
	return buildBatchCore(s, datasets, blind, nil)
}

func buildBatchCore(s Schema, datasets []Dataset, blind func() (*big.Int, error), metrics *BuildMetrics) (*Batch, error) {
	if err := s.Validate(); err != nil {
		return nil, err
	}
	if len(datasets) == 0 || len(datasets) > 1<<s.Config.AggregateDepth {
		return nil, fmt.Errorf("invalid dataset count")
	}
	s.Fields = append([]Object{}, s.Fields...)
	s.Attributes = append([]Object{}, s.Attributes...)
	b := &Batch{Schema: s}
	roots := []*big.Int{}
	for di, d := range datasets {
		if di > 0 && d.ID <= datasets[di-1].ID {
			return nil, fmt.Errorf("datasets must have sorted unique IDs")
		}
		if len(d.Attributes) != len(s.Attributes) || len(d.Records) > 1<<s.Config.RecordDepth {
			return nil, fmt.Errorf("dataset shape mismatch")
		}
		built := builtDataset{id: d.ID}
		hashes := []*big.Int{}
		var leafStart time.Time
		if metrics != nil {
			leafStart = time.Now()
		}
		for j, v := range d.Attributes {
			leaf, err := makeLeafWithBlind(s.Config.Schema, d.ID, 0, s.Attributes[j], v, blind)
			if err != nil {
				return nil, err
			}
			built.attributes = append(built.attributes, leaf)
			hashes = append(hashes, leaf.Hash)
		}
		if metrics != nil {
			metrics.AttributeLeafNS += time.Since(leafStart).Nanoseconds()
		}
		// TagEmpty is the hash domain. Its discriminator identifies the empty
		// leaf's role: object kinds for fields/attributes, tree tags for
		// record roots and dataset roots in the aggregate tree.
		empty, _ := Hash(TagEmpty, Int(s.Config.Schema), Int(uint64(Attribute)))
		var err error
		built.attributeTree, err = newSparseTree(TagAttributes, s.Config.AttributeDepth, hashes, empty)
		if err != nil {
			return nil, err
		}
		built.attributePadding, err = paddingWithBlind(s.Config.AttributePaddingDepth(), blind)
		if err != nil {
			return nil, err
		}
		built.attributeRoot, err = built.attributePadding.Root(TagAttributePadding, built.attributeTree.root)
		if err != nil {
			return nil, err
		}
		recordRoots := []*big.Int{}
		for ri, r := range d.Records {
			if ri > 0 && r.ID <= d.Records[ri-1].ID || len(r.Values) != len(s.Fields) {
				return nil, fmt.Errorf("record shape/order mismatch")
			}
			rec := builtRecord{id: r.ID}
			hashes = nil
			if metrics != nil {
				leafStart = time.Now()
			}
			for j, v := range r.Values {
				leaf, err := makeLeafWithBlind(s.Config.Schema, d.ID, r.ID, s.Fields[j], v, blind)
				if err != nil {
					return nil, err
				}
				rec.leaves = append(rec.leaves, leaf)
				hashes = append(hashes, leaf.Hash)
			}
			if metrics != nil {
				metrics.FieldLeafNS += time.Since(leafStart).Nanoseconds()
			}
			empty, _ = Hash(TagEmpty, Int(s.Config.Schema), Int(uint64(Field)))
			rec.tree, err = newSparseTree(TagFields, s.Config.FieldDepth, hashes, empty)
			if err != nil {
				return nil, err
			}
			built.records = append(built.records, rec)
			recordRoots = append(recordRoots, rec.tree.root)
		}
		empty, _ = Hash(TagEmpty, Int(s.Config.Schema), Int(TagRecords))
		built.recordTree, err = newSparseTree(TagRecords, s.Config.RecordDepth, recordRoots, empty)
		if err != nil {
			return nil, err
		}
		built.root, err = Hash(TagDataset, Int(s.Config.Schema), Int(d.ID), built.attributeRoot, built.recordTree.root)
		if err != nil {
			return nil, err
		}
		b.datasets = append(b.datasets, built)
		roots = append(roots, built.root)
	}
	empty, _ := Hash(TagEmpty, Int(s.Config.Schema), Int(TagAggregate))
	var err error
	b.aggregate, err = newSparseTree(TagAggregate, s.Config.AggregateDepth, roots, empty)
	if err != nil {
		return nil, err
	}
	b.padding, err = paddingWithBlind(s.Config.PaddingDepth(), blind)
	if err != nil {
		return nil, err
	}
	b.Root, err = b.padding.Root(TagPadding, b.aggregate.root)
	return b, err
}
func makeLeafWithBlind(schema, did, rid uint64, o Object, v Value, blind func() (*big.Int, error)) (Leaf, error) {
	v.Bytes = append([]byte(nil), v.Bytes...)
	salt, err := blind()
	if err != nil {
		return Leaf{}, err
	}
	h, err := LeafHash(schema, did, rid, o, v, salt)
	return Leaf{Object: o, DatasetID: did, RecordID: rid, Value: v, Salt: salt, Hash: h}, err
}
func (b *Batch) Leaf(dataset, record int, o Object) (Leaf, error) {
	if dataset < 0 || dataset >= len(b.datasets) {
		return Leaf{}, fmt.Errorf("dataset index out of range")
	}
	d := b.datasets[dataset]
	var leaf Leaf
	if o.Kind == Attribute {
		if o.Position < 0 || o.Position >= len(d.attributes) {
			return Leaf{}, fmt.Errorf("attribute index out of range")
		}
		leaf = d.attributes[o.Position]
	} else {
		if record < 0 || record >= len(d.records) || o.Position < 0 || o.Position >= len(d.records[record].leaves) {
			return Leaf{}, fmt.Errorf("record/field index out of range")
		}
		leaf = d.records[record].leaves[o.Position]
	}
	if leaf.Object != o {
		return Leaf{}, fmt.Errorf("object does not match schema")
	}
	leaf.Value.Bytes = append([]byte(nil), leaf.Value.Bytes...)
	leaf.Salt = new(big.Int).Set(leaf.Salt)
	leaf.Hash = new(big.Int).Set(leaf.Hash)
	return leaf, nil
}
