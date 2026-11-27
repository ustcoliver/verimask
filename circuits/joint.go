package verimask

import (
	"github.com/consensys/gnark/frontend"
	"sort"
)

func jointObjects(api frontend.API, x *ROCircuit, kind Kind, depth int, tag uint64) frontend.Variable {
	nodes := map[int]frontend.Variable{}
	owners := map[int][]int{}
	for j, o := range x.Config.Objects {
		if o.Kind == kind {
			if prev, ok := nodes[o.Position]; ok {
				api.AssertIsEqual(prev, x.Leaves[j])
			}
			nodes[o.Position] = x.Leaves[j]
			owners[o.Position] = append(owners[o.Position], j)
		}
	}
	for level := 0; level < depth; level++ {
		keys := make([]int, 0, len(nodes))
		for k := range nodes {
			keys = append(keys, k)
		}
		sort.Ints(keys)
		next := map[int]frontend.Variable{}
		nextOwners := map[int][]int{}
		for _, pos := range keys {
			group := owners[pos]
			sibling, known := nodes[pos^1]
			if !known {
				sibling = x.ObjectPaths[group[0]].Siblings[level]
			}
			for _, j := range group {
				api.AssertIsEqual(x.ObjectPaths[j].Directions[level], pos&1)
				api.AssertIsEqual(x.ObjectPaths[j].Siblings[level], sibling)
			}
			parent := pos >> 1
			if _, done := next[parent]; !done {
				left, right := nodes[pos], sibling
				if pos&1 == 1 {
					left, right = right, left
				}
				next[parent] = nodeCircuit(api, tag, level, left, right)
			}
			nextOwners[parent] = append(nextOwners[parent], group...)
		}
		nodes, owners = next, nextOwners
	}
	return nodes[0]
}
