package main

import (
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"os"
	"path/filepath"
)

func setupFields(sel selection, out string) {
	c, e := configuration(sel)
	must(e)
	sh, e := shapes(c)
	must(e)
	must(os.MkdirAll(filepath.Join(out, "trusted"), 0700))
	receiver := verimask.RoundReceiverConfig{}
	stats := map[string]any{}
	names := []string{}
	for i := range c.CH {
		names = append(names, fmt.Sprintf("ch%d", i))
	}
	names = append(names, "ro")
	for _, n := range names {
		dir := filepath.Join(out, n)
		var s *verimask.Suite
		if _, e = os.Stat(filepath.Join(dir, "metadata.json")); e == nil {
			s, e = verimask.LoadSuite(dir, sh[n])
			must(e)
		} else {
			if _, err := os.Stat(dir); !os.IsNotExist(err) {
				panic("partial setup directory; retain it and use a new root")
			}
			fmt.Println("local test setup", n)
			s, e = verimask.TestSetup("groth16", sh[n])
			must(e)
			_, e = s.Save(dir)
			must(e)
		}
		refPath := filepath.Join(out, "trusted", n+"-reference.json")
		var ref verimask.VerifierReference
		if _, e = os.Stat(refPath); e == nil {
			read(refPath, &ref)
			_, e = verimask.LoadPublicVerifier(filepath.Join(out, "trusted", n), sh[n], ref)
			must(e)
		} else {
			ref, e = s.SaveVerifier(filepath.Join(out, "trusted", n), sh[n])
			must(e)
			write(refPath, ref)
		}
		if n == "ro" {
			receiver.RO = ref
		} else {
			receiver.CH = append(receiver.CH, ref)
		}
		constraints := s.CS.GetNbConstraints()
		domain := 1
		for domain < constraints {
			domain *= 2
		}
		stats[n] = map[string]any{"constraints": constraints, "ntt_domain": domain, "descriptor": s.Descriptor}
	}
	write(filepath.Join(out, "trusted/keys.json"), receiver)
	write(filepath.Join(out, "setup.json"), map[string]any{"complete": true, "fields": 3, "ch_per_record": len(c.CH), "circuits": stats, "scope": "local test Groth16 Setup, excluded from proof generation time"})
}
