package verimask

import (
	"fmt"
	"github.com/consensys/gnark/frontend"
	"math/big"
)

type ConstraintKind uint8

const (
	Unconstrained ConstraintKind = iota
	Range
	Subset
	Prefix
)

type MaskKind uint8

const (
	Identity MaskKind = iota
	Precision
	PositionMask
	Interval
	ConditionOnly
)

type CHConfig struct {
	Schema     uint64            `json:"schema"`
	Object     Object            `json:"object"`
	Constraint ConstraintKind    `json:"constraint"`
	Mask       MaskKind          `json:"mask"`
	Candidates int               `json:"candidates,omitempty"`
	Additional []ConditionConfig `json:"additional,omitempty"`
}

// At most four statically compiled conditions; one common object and mask.
type ConditionConfig struct {
	Constraint ConstraintKind `json:"constraint"`
	Candidates int            `json:"candidates,omitempty"`
}

func additionalConfig(c CHConfig, condition ConditionConfig) CHConfig {
	c.Additional = nil
	c.Constraint = condition.Constraint
	c.Candidates = condition.Candidates
	return c
}

func (c CHConfig) Validate() error {
	if len(c.Additional) > 3 {
		return fmt.Errorf("at most four conditions")
	}
	for _, condition := range c.Additional {
		if condition.Constraint == Unconstrained {
			return fmt.Errorf("empty additional condition")
		}
		if err := additionalConfig(c, condition).Validate(); err != nil {
			return err
		}
	}
	if err := c.Object.Validate(); err != nil {
		return err
	}
	if c.Constraint > Prefix || c.Mask > ConditionOnly {
		return fmt.Errorf("unknown rule")
	}
	if c.Constraint == Range && c.Object.Type != Number || c.Constraint == Prefix && c.Object.Type != Bytes {
		return fmt.Errorf("constraint/type mismatch")
	}
	if c.Constraint == Subset {
		if c.Candidates < 1 || c.Candidates > 16 {
			return fmt.Errorf("subset capacity must be 1..16")
		}
	} else if c.Candidates != 0 {
		return fmt.Errorf("unexpected candidates")
	}
	if (c.Mask == Precision || c.Mask == Interval) && c.Object.Type != Number || c.Mask == PositionMask && c.Object.Type != Bytes {
		return fmt.Errorf("mask/type mismatch")
	}
	if c.Mask == ConditionOnly && c.Constraint == Unconstrained {
		return fmt.Errorf("condition-only object needs a condition")
	}
	return nil
}

type CHCircuit struct {
	PackedPublic  []frontend.Variable `gnark:",public"`
	Config        CHConfig            `gnark:"-"`
	SID           frontend.Variable
	Round         frontend.Variable
	ObjectIndex   frontend.Variable
	Tau           frontend.Variable
	Digest        frontend.Variable
	Commitment    frontend.Variable
	Min           []frontend.Variable
	Max           []frontend.Variable
	Candidates    [][]frontend.Variable
	Pattern       []frontend.Variable
	Quantum       []frontend.Variable
	MaskPositions []frontend.Variable
	MaskByte      []frontend.Variable
	Value         []frontend.Variable
	Output        []frontend.Variable
	DatasetID     frontend.Variable
	RecordID      frontend.Variable
	Salt          frontend.Variable
	Opening       frontend.Variable
	Leaf          frontend.Variable
	Quotient      frontend.Variable
	Remainder     frontend.Variable
	Extra         []*CHCircuit
}

func NewCH(c CHConfig) (*CHCircuit, error) {
	if err := c.Validate(); err != nil {
		return nil, err
	}
	x := &CHCircuit{Config: c, Value: make([]frontend.Variable, c.Object.Width())}
	switch c.Constraint {
	case Range:
		x.Min = make([]frontend.Variable, 2)
		x.Max = make([]frontend.Variable, 2)
	case Subset:
		for j := 0; j < c.Candidates; j++ {
			x.Candidates = append(x.Candidates, make([]frontend.Variable, c.Object.Width()))
		}
	case Prefix:
		x.Pattern = make([]frontend.Variable, c.Object.Width())
	}
	switch c.Mask {
	case ConditionOnly:
	case Interval:
		x.Output = make([]frontend.Variable, 4)
		x.Quantum = make([]frontend.Variable, 1)
	default:
		x.Output = make([]frontend.Variable, c.Object.Width())
	}
	if c.Mask == Precision {
		x.Quantum = make([]frontend.Variable, 1)
	}
	if c.Mask == PositionMask {
		x.MaskPositions = make([]frontend.Variable, c.Object.MaxBytes)
		x.MaskByte = make([]frontend.Variable, 1)
	}
	_, _, widths := publicParts(x)
	x.PackedPublic = make([]frontend.Variable, 4+packedCount(widths))
	for _, condition := range c.Additional {
		extra, err := NewCH(additionalConfig(c, condition))
		if err != nil {
			return nil, err
		}
		x.Extra = append(x.Extra, extra)
	}
	return x, nil
}

func equalValue(api frontend.API, a, b []frontend.Variable) frontend.Variable {
	eq := frontend.Variable(1)
	for j := range a {
		eq = api.Mul(eq, api.IsZero(api.Sub(a[j], b[j])))
	}
	return eq
}

func (c *CHCircuit) Define(api frontend.API) error {
	if err := c.Config.Validate(); err != nil {
		return err
	}
	full, bounded, widths := publicParts(c)
	expected := append(full, compactPackCircuit(api, bounded, widths)...)
	if len(c.PackedPublic) != len(expected) {
		return fmt.Errorf("packed public shape mismatch")
	}
	for j := range expected {
		api.AssertIsEqual(c.PackedPublic[j], expected[j])
	}

	o := c.Config.Object
	valueActive := constrainValue(api, o, c.Value)
	api.ToBinary(c.DatasetID, 64)
	api.ToBinary(c.RecordID, 64)
	api.ToBinary(c.Round, 64)
	api.ToBinary(c.ObjectIndex, 64)
	api.ToBinary(c.Salt, 128)
	api.ToBinary(c.Opening, 128)
	if o.Kind == Attribute {
		api.AssertIsEqual(c.RecordID, 0)
	}
	switch c.Config.Constraint {
	case Range:
		constrainValue(api, o, c.Min)
		constrainValue(api, o, c.Max)
		bias := new(big.Int).Lsh(big.NewInt(1), 63)
		cmp := comparator(api, 64)
		cmp.AssertIsLessEq(api.Add(bias, numericScalar(api, c.Min)), api.Add(bias, numericScalar(api, c.Value)))
		cmp.AssertIsLessEq(api.Add(bias, numericScalar(api, c.Value)), api.Add(bias, numericScalar(api, c.Max)))
	case Subset:
		sum := frontend.Variable(0)
		for _, v := range c.Candidates {
			constrainValue(api, o, v)
			sum = api.Add(sum, equalValue(api, c.Value, v))
		}
		api.AssertIsEqual(api.IsZero(sum), 0)
	case Prefix:
		patternActive := constrainValue(api, o, c.Pattern)
		cmp := comparator(api, 8)
		cmp.AssertIsLessEq(c.Pattern[0], c.Value[0])
		for j := 0; j < o.MaxBytes; j++ {
			api.AssertIsEqual(api.Mul(patternActive[j], api.Sub(c.Value[j+1], c.Pattern[j+1])), 0)
		}
	}
	switch c.Config.Mask {
	case Identity:
		for j := range c.Value {
			api.AssertIsEqual(c.Value[j], c.Output[j])
		}
	case ConditionOnly:
	case PositionMask:
		api.ToBinary(c.MaskByte[0], 8)
		api.AssertIsEqual(c.Output[0], c.Value[0])
		for j := 0; j < o.MaxBytes; j++ {
			api.AssertIsBoolean(c.MaskPositions[j])
			active := valueActive[j]
			expected := api.Mul(active, api.Select(c.MaskPositions[j], c.MaskByte[0], c.Value[j+1]))
			api.AssertIsEqual(expected, c.Output[j+1])
		}
	case Precision, Interval:
		q := c.Quantum[0]
		api.ToBinary(q, 63)
		api.AssertIsDifferent(q, 0)
		api.ToBinary(c.Quotient, 64)
		api.ToBinary(c.Remainder, 64)
		api.AssertIsEqual(c.Value[0], api.Add(api.Mul(q, c.Quotient), c.Remainder))
		comparator(api, 64).AssertIsLess(c.Remainder, q)
		magnitude := api.Add(api.Mul(q, c.Quotient), api.Mul(c.Value[1], api.Sub(1, api.IsZero(c.Remainder)), q))
		lower := api.Mul(api.Sub(1, api.Mul(2, c.Value[1])), magnitude)
		constrainValue(api, o, c.Output[:2])
		api.AssertIsEqual(numericScalar(api, c.Output[:2]), lower)
		if c.Config.Mask == Interval {
			constrainValue(api, o, c.Output[2:])
			api.AssertIsEqual(numericScalar(api, c.Output[2:]), api.Add(lower, q))
		}
	}
	if c.Config.Mask != Precision && c.Config.Mask != Interval {
		api.AssertIsEqual(c.Quotient, 0)
		api.AssertIsEqual(c.Remainder, 0)
	}
	api.AssertIsEqual(c.Leaf, compactLeafCircuit(api, c.Config, c))
	api.AssertIsEqual(c.Digest, hashCircuit(api, TagSessionDigest, c.Leaf, c.Tau))
	api.AssertIsEqual(c.Commitment, compactOutputCircuit(api, c.Config, c))
	if len(c.Extra) != len(c.Config.Additional) {
		return fmt.Errorf("additional condition shape")
	}
	for _, extra := range c.Extra {
		if err := extra.Define(api); err != nil {
			return err
		}
		for _, pair := range [][2]frontend.Variable{{c.SID, extra.SID}, {c.Tau, extra.Tau}, {c.Round, extra.Round}, {c.ObjectIndex, extra.ObjectIndex}, {c.DatasetID, extra.DatasetID}, {c.RecordID, extra.RecordID}, {c.Salt, extra.Salt}, {c.Opening, extra.Opening}, {c.Leaf, extra.Leaf}, {c.Digest, extra.Digest}, {c.Commitment, extra.Commitment}} {
			api.AssertIsEqual(pair[0], pair[1])
		}
		for j := range c.Value {
			api.AssertIsEqual(c.Value[j], extra.Value[j])
		}
		for j := range c.Output {
			api.AssertIsEqual(c.Output[j], extra.Output[j])
		}
	}
	return nil
}

type CHParameters struct {
	Min, Max      Value
	Candidates    []Value
	Pattern       Value
	Quantum       uint64
	MaskPositions []bool
	MaskByte      byte
	Additional    []CHParameters `json:",omitempty"`
}

func extraParameters(p CHParameters, i int) (CHParameters, error) {
	if i >= len(p.Additional) || len(p.Additional[i].Additional) > 0 {
		return CHParameters{}, fmt.Errorf("additional parameter shape")
	}
	e := p.Additional[i]
	e.Quantum = p.Quantum
	e.MaskPositions = p.MaskPositions
	e.MaskByte = p.MaskByte
	return e, nil
}

type CHInput struct {
	SID, Tau                                *big.Int
	Round, ObjectIndex, DatasetID, RecordID uint64
	Value                                   Value
	Salt, Opening                           *big.Int
}

func MaskOutput(c CHConfig, p CHParameters, v Value) ([]Value, error) {
	if err := c.Validate(); err != nil {
		return nil, err
	}
	if _, err := c.Object.Assignment(v); err != nil {
		return nil, err
	}
	switch c.Mask {
	case Identity:
		return []Value{v}, nil
	case ConditionOnly:
		return nil, nil
	case PositionMask:
		if len(p.MaskPositions) != c.Object.MaxBytes {
			return nil, fmt.Errorf("mask width mismatch")
		}
		out := append([]byte(nil), v.Bytes...)
		for j := range out {
			if p.MaskPositions[j] {
				out[j] = p.MaskByte
			}
		}
		return []Value{{Bytes: out}}, nil
	case Precision, Interval:
		if p.Quantum == 0 || p.Quantum > 1<<63-1 {
			return nil, fmt.Errorf("quantum must be positive int63")
		}
		q := Int(p.Quantum)
		low := new(big.Int).Mul(new(big.Int).Div(big.NewInt(v.Number), q), q)
		if !low.IsInt64() {
			return nil, fmt.Errorf("mask result overflows int64")
		}
		out := []Value{Numeric(low.Int64())}
		if c.Mask == Interval {
			high := new(big.Int).Add(low, q)
			if !high.IsInt64() {
				return nil, fmt.Errorf("interval overflows int64")
			}
			out = append(out, Numeric(high.Int64()))
		}
		return out, nil
	}
	return nil, fmt.Errorf("unknown mask")
}

// OutputCommitment is also the receiver's delivery-opening check. Constant
// condition-only output has its own mask tag and no business-value payload.
func OutputCommitment(c CHConfig, in CHInput, out []Value) (*big.Int, error) {
	return compactOutputNative(c, in, out)
}

func assignParameters(x *CHCircuit, p CHParameters) error {
	c := x.Config
	if len(p.Additional) != len(c.Additional) {
		return fmt.Errorf("additional parameter count")
	}
	for i, extra := range x.Extra {
		e, err := extraParameters(p, i)
		if err != nil {
			return err
		}
		if err = assignParameters(extra, e); err != nil {
			return err
		}
	}
	var err error
	switch c.Constraint {
	case Range:
		x.Min, err = c.Object.Assignment(p.Min)
		if err == nil {
			x.Max, err = c.Object.Assignment(p.Max)
		}
	case Subset:
		if len(p.Candidates) != c.Candidates {
			return fmt.Errorf("candidate count mismatch")
		}
		for j := range p.Candidates {
			x.Candidates[j], err = c.Object.Assignment(p.Candidates[j])
			if err != nil {
				break
			}
		}
	case Prefix:
		x.Pattern, err = c.Object.Assignment(p.Pattern)
	}
	if err != nil {
		return err
	}
	if c.Mask == PositionMask {
		if len(p.MaskPositions) != c.Object.MaxBytes {
			return fmt.Errorf("mask width mismatch")
		}
		for j := range x.MaskPositions {
			x.MaskPositions[j] = 0
			if p.MaskPositions[j] {
				x.MaskPositions[j] = 1
			}
		}
		x.MaskByte[0] = p.MaskByte
	}
	if c.Mask == Precision || c.Mask == Interval {
		if p.Quantum == 0 || p.Quantum > 1<<63-1 {
			return fmt.Errorf("quantum must be positive int63")
		}
		x.Quantum[0] = p.Quantum
	}
	return nil
}

func AssignCH(c CHConfig, p CHParameters, in CHInput) (*CHCircuit, []Value, error) {
	x, err := NewCH(c)
	if err != nil {
		return nil, nil, err
	}
	x.SID = in.SID
	x.Round = in.Round
	x.ObjectIndex = in.ObjectIndex
	x.Tau = in.Tau
	x.DatasetID = in.DatasetID
	x.RecordID = in.RecordID
	x.Salt = in.Salt
	x.Opening = in.Opening
	x.Quotient = 0
	x.Remainder = 0
	x.Value, err = c.Object.Assignment(in.Value)
	if err != nil {
		return nil, nil, err
	}
	if err = assignParameters(x, p); err != nil {
		return nil, nil, err
	}
	out, err := MaskOutput(c, p, in.Value)
	if err != nil {
		return nil, nil, err
	}
	x.Output = nil
	for _, v := range out {
		a, e := c.Object.Assignment(v)
		if e != nil {
			return nil, nil, e
		}
		x.Output = append(x.Output, a...)
	}
	if c.Mask == Precision || c.Mask == Interval {
		x.Quantum[0] = p.Quantum
		quo, rem := new(big.Int), new(big.Int)
		quo.QuoRem(new(big.Int).Abs(big.NewInt(in.Value.Number)), Int(p.Quantum), rem)
		x.Quotient = quo
		x.Remainder = rem
	}
	leaf, err := LeafHash(c.Schema, in.DatasetID, in.RecordID, c.Object, in.Value, in.Salt)
	if err != nil {
		return nil, nil, err
	}
	x.Leaf = leaf
	x.Digest, err = Hash(TagSessionDigest, leaf, in.Tau)
	if err != nil {
		return nil, nil, err
	}
	x.Commitment, err = OutputCommitment(c, in, out)
	if err != nil {
		return nil, nil, err
	}
	x.PackedPublic, err = EncodeCHPublic(x)
	if err != nil {
		return nil, nil, err
	}
	for i, condition := range c.Additional {
		params, e := extraParameters(p, i)
		if e != nil {
			return nil, nil, e
		}
		extra, _, e := AssignCH(additionalConfig(c, condition), params, in)
		if e != nil {
			return nil, nil, e
		}
		x.Extra[i] = extra
	}
	return x, out, nil
}
