package main

import "testing"

func TestExactSourceFixedPoint(t *testing.T) {
	cases := []struct {
		raw    string
		places int
		want   int64
	}{{"NaN", 14, -9223372036854775808}, {"0", 14, 0}, {"-0e-999", 0, 0}, {"-123.456", 3, -123456}, {"+001.2300", 2, 123}, {"1.23456789012345e-1", 15, 123456789012345}, {"9.223372036854775807e18", 0, 9223372036854775807}, {".5", 1, 5}, {"1e3", 2, 100000}}
	for _, c := range cases {
		v, e := fixed(c.raw, c.places)
		if e != nil || v != c.want {
			t.Fatalf("%s / %d: %d %v", c.raw, c.places, v, e)
		}
	}
	for _, raw := range []string{"-9223372036854775808", "9223372036854775808", "Infinity", "1.001", "1e-5", "1..0", "1_000"} {
		if _, e := fixed(raw, 2); e == nil {
			t.Fatalf("invalid value accepted: %s", raw)
		}
	}
}
