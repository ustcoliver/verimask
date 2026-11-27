package verimask

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	"math/big"
)

type ROConfig struct {
	IMT     IMTConfig `json:"imt"`
	Objects []Object  `json:"objects"`
	Roots   int       `json:"roots"`
}

func (c ROConfig) Validate() error {
	if err := c.IMT.Validate(); err != nil {
		return err
	}
	if c.Roots < 1 || c.Roots > 16 || len(c.Objects) < 1 || len(c.Objects) > 32 {
		return fmt.Errorf("unsupported root/object count")
	}
	seen := map[string]bool{}
	positions := map[string]bool{}
	for _, o := range c.Objects {
		if err := o.Validate(); err != nil {
			return err
		}
		key := fmt.Sprint(o.Kind, "/", o.ID)
		if seen[key] {
			return fmt.Errorf("duplicate requested object")
		}
		seen[key] = true
		position := fmt.Sprint(o.Kind, "/", o.Position)
		if positions[position] {
			return fmt.Errorf("requested objects share a tree position")
		}
		positions[position] = true
		depth := c.IMT.FieldDepth
		if o.Kind == Attribute {
			depth = c.IMT.AttributeDepth
		}
		if o.Position >= 1<<depth {
			return fmt.Errorf("object position exceeds tree capacity")
		}
	}
	return nil
}

type CircuitPath struct {
	Siblings   []frontend.Variable
	Directions []frontend.Variable
}

func pathShape(n int) CircuitPath {
	return CircuitPath{Siblings: make([]frontend.Variable, n), Directions: make([]frontend.Variable, n)}
}
func assignPath(p Path) CircuitPath {
	out := pathShape(len(p.Siblings))
	for j := range p.Siblings {
		out.Siblings[j] = p.Siblings[j]
		out.Directions[j] = p.Directions[j]
	}
	return out
}
func pathCircuit(api frontend.API, p CircuitPath, tag uint64, start frontend.Variable, position int) frontend.Variable {
	current := start
	for level, sibling := range p.Siblings {
		bit := p.Directions[level]
		api.AssertIsBoolean(bit)
		if position >= 0 {
			api.AssertIsEqual(bit, (position>>level)&1)
		}
		l := api.Select(bit, sibling, current)
		r := api.Select(bit, current, sibling)
		current = nodeCircuit(api, tag, level, l, r)
	}
	return current
}

type ROCircuit struct {
	Config           ROConfig            `gnark:"-"`
	Tau              frontend.Variable   `gnark:",public"`
	Digests          []frontend.Variable `gnark:",public"`
	Roots            []frontend.Variable `gnark:",public"`
	Leaves           []frontend.Variable
	ObjectPaths      []CircuitPath
	EntryRoot        frontend.Variable
	AttributeRoot    frontend.Variable
	RecordTreeRoot   frontend.Variable
	DatasetID        frontend.Variable
	AttributePadding CircuitPath
	RecordPath       CircuitPath
	AggregatePath    CircuitPath
	Padding          CircuitPath
	RootIndex        frontend.Variable
}

func NewRO(c ROConfig) (*ROCircuit, error) {
	if err := c.Validate(); err != nil {
		return nil, err
	}
	n := len(c.Objects)
	x := &ROCircuit{Config: c, Digests: make([]frontend.Variable, n), Roots: make([]frontend.Variable, c.Roots), Leaves: make([]frontend.Variable, n), ObjectPaths: make([]CircuitPath, n), AttributePadding: pathShape(c.IMT.AttributePaddingDepth()), AggregatePath: pathShape(c.IMT.AggregateDepth), Padding: pathShape(c.IMT.PaddingDepth())}
	fields := false
	for j, o := range c.Objects {
		depth := c.IMT.FieldDepth
		if o.Kind == Attribute {
			depth = c.IMT.AttributeDepth
		} else {
			fields = true
		}
		x.ObjectPaths[j] = pathShape(depth)
	}
	if fields {
		x.RecordPath = pathShape(c.IMT.RecordDepth)
	}
	return x, nil
}
func (x *ROCircuit) Define(api frontend.API) error {
	if err := x.Config.Validate(); err != nil {
		return err
	}
	api.ToBinary(x.DatasetID, 64)
	fields := false
	for j, o := range x.Config.Objects {
		api.AssertIsEqual(x.Digests[j], hashCircuit(api, TagSessionDigest, x.Leaves[j], x.Tau))
		if o.Kind == Field {
			fields = true
		}
	}
	if fields {
		api.AssertIsEqual(jointObjects(api, x, Field, x.Config.IMT.FieldDepth, TagFields), x.EntryRoot)
	}
	attrs := false
	for _, o := range x.Config.Objects {
		if o.Kind == Attribute {
			attrs = true
		}
	}
	if attrs {
		api.AssertIsEqual(jointObjects(api, x, Attribute, x.Config.IMT.AttributeDepth, TagAttributes), x.AttributeRoot)
	}

	if fields {
		api.AssertIsEqual(pathCircuit(api, x.RecordPath, TagRecords, x.EntryRoot, -1), x.RecordTreeRoot)
	} else {
		api.AssertIsEqual(x.EntryRoot, 0)
	}
	attr := pathCircuit(api, x.AttributePadding, TagAttributePadding, x.AttributeRoot, -1)
	dataset := hashCircuit(api, TagDataset, x.Config.IMT.Schema, x.DatasetID, attr, x.RecordTreeRoot)
	aggregate := pathCircuit(api, x.AggregatePath, TagAggregate, dataset, -1)
	root := pathCircuit(api, x.Padding, TagPadding, aggregate, -1)
	// Internal index is zero-based; the paper's z is RootIndex+1. This also
	// rejects unused indices for a non-power-of-two root-list length.
	api.ToBinary(x.RootIndex, 4)
	selected := frontend.Variable(0)
	count := frontend.Variable(0)
	for j, r := range x.Roots {
		match := api.IsZero(api.Sub(x.RootIndex, j))
		count = api.Add(count, match)
		selected = api.Add(selected, api.Mul(match, r))
	}
	api.AssertIsEqual(count, 1)
	api.AssertIsEqual(root, selected)
	return nil
}

func AssignRO(c ROConfig, b *Batch, dataset, record int, tau *big.Int, roots []*big.Int, index int) (*ROCircuit, error) {
	x, err := NewRO(c)
	if err != nil {
		return nil, err
	}
	if b == nil || b.Schema.Config != c.IMT || dataset < 0 || dataset >= len(b.datasets) || len(roots) != c.Roots || index < 0 || index >= len(roots) {
		return nil, fmt.Errorf("RO/batch configuration mismatch")
	}
	for _, r := range append(append([]*big.Int{}, roots...), tau) {
		if _, err := canonicalVariable(r); err != nil {
			return nil, err
		}
	}
	if roots[index].Cmp(b.Root) != 0 {
		return nil, fmt.Errorf("selected root does not endorse batch")
	}
	d := b.datasets[dataset]
	x.Tau = tau
	x.DatasetID = d.id
	x.AttributeRoot = d.attributeTree.root
	x.RecordTreeRoot = d.recordTree.root
	x.EntryRoot = 0
	x.RootIndex = index
	x.AttributePadding = assignPath(d.attributePadding)
	x.AggregatePath = assignPath(b.aggregate.path(b.datasetPosition(dataset)))
	x.Padding = assignPath(b.padding)
	for j, o := range c.Objects {
		leaf, err := b.Leaf(dataset, record, o)
		if err != nil {
			return nil, err
		}
		x.Leaves[j] = leaf.Hash
		x.Digests[j], err = Hash(TagSessionDigest, leaf.Hash, tau)
		if err != nil {
			return nil, err
		}
		if o.Kind == Field {
			x.EntryRoot = d.records[record].tree.root
			x.RecordPath = assignPath(d.recordTree.path(record))
			x.ObjectPaths[j] = assignPath(d.records[record].tree.path(o.Position))
		} else {
			x.ObjectPaths[j] = assignPath(d.attributeTree.path(o.Position))
		}
	}
	for j, r := range roots {
		x.Roots[j] = r
	}
	return x, nil
}

// Proof verification alone is not request/session acceptance. This receiver
// check implements the manuscript's checks outside the simplified RO relation.
func CheckLink(ch *CHCircuit, ro *ROCircuit, slot int, sid, tau *big.Int, round, index uint64) error {
	if ch == nil {
		return fmt.Errorf("nil CH")
	}
	decoded, err := DecodeCHPublic(ch.Config, ch.PackedPublic)
	if err != nil {
		return err
	}
	return checkDecodedLink(decoded, ro, slot, sid, tau, round, index)
}

func checkDecodedLink(ch *CHCircuit, ro *ROCircuit, slot int, sid, tau *big.Int, round, index uint64) error {
	if ch == nil || ro == nil || slot < 0 || slot >= len(ro.Config.Objects) || slot >= len(ro.Digests) || ch.Config.Object != ro.Config.Objects[slot] || ch.Config.Schema != ro.Config.IMT.Schema {
		return fmt.Errorf("object/configuration mismatch")
	}
	for _, pair := range [][2]frontend.Variable{{ch.SID, sid}, {ch.Tau, tau}, {ro.Tau, tau}, {ch.Round, Int(round)}, {ch.ObjectIndex, Int(index)}, {ch.Digest, ro.Digests[slot]}} {
		if err := compareVariables(pair[0], pair[1]); err != nil {
			return fmt.Errorf("CH/RO session or digest mismatch: %w", err)
		}
	}
	return nil
}
