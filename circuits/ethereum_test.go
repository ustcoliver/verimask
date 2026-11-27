package verimask

import (
	"github.com/ustcoliver/verimask/payment"
	"math/big"
	"testing"
)

func TestExtendedPaymentBounds(t *testing.T) {
	for _, n := range []int{1, 10, 100, 1000, MaxPaymentRounds} {
		c, err := NewPaymentChain(n, payment.Keccak256)
		if err != nil {
			t.Fatal(err)
		}
		token, err := c.Token(n)
		if err != nil {
			t.Fatal(err)
		}
		if err = VerifyPayment(c.Anchor(), token, n, payment.Keccak256); err != nil {
			t.Fatal(err)
		}
		if VerifyPayment(c.Anchor(), new(big.Int).Add(token, Int(1)), n, payment.Keccak256) == nil {
			t.Fatal("wrong token accepted")
		}
		if _, err = c.Token(n + 1); err == nil {
			t.Fatal("out of range token")
		}
	}
	for _, n := range []int{0, -1, MaxPaymentRounds + 1} {
		if _, err := NewPaymentChain(n, payment.Keccak256); err == nil {
			t.Fatal("out of range chain")
		}
	}
	if VerifyPayment(Int(0), Int(0), MaxPaymentRounds+1, payment.Keccak256) == nil {
		t.Fatal("out of range verification")
	}
}

func TestProtocolDimensions(t *testing.T) {
	r, s, err := (ProtocolOptions{}).dimensions()
	if err != nil || r != 3 || s != 2 {
		t.Fatal("original fixture defaults changed")
	}
	for _, o := range []ProtocolOptions{{Rounds: -1}, {Rounds: 1025}, {Sessions: 9}, {ActivationFile: "active"}} {
		if _, _, err = o.dimensions(); err == nil {
			t.Fatal("invalid fixture dimensions")
		}
	}
	if _, _, err = (ProtocolOptions{Rounds: 1024, Sessions: 1, ActivationFile: "active"}).dimensions(); err != nil {
		t.Fatal(err)
	}
}

func TestPaymentAndSignatureDomains(t *testing.T) {
	chain, e := NewPaymentChain(3, payment.Keccak256)
	if e != nil {
		t.Fatal(e)
	}
	key, e := NewSigningKey()
	if e != nil {
		t.Fatal(e)
	}
	address := SignerAddress(key)
	domain := MessageDomain{ChainID: Int(31337), Contract: make([]byte, 20)}
	sid := Int(123)
	r := NewPaymentReceiver(sid, chain.Anchor(), domain, address, 3, payment.Keccak256)
	for i := 1; i <= 3; i++ {
		token, _ := chain.Token(i)
		sig, e := SignMessage(key, domain, sid, uint64(i), 4, ABIHash(N(token)))
		if e != nil {
			t.Fatal(e)
		}
		if i == 1 {
			if r.Accept(2, token, sig) == nil {
				t.Fatal("skipped payment")
			}
			if VerifyMessage(address, domain, sid, 1, 3, ABIHash(N(token)), sig) == nil {
				t.Fatal("role replay")
			}
			changed := domain
			changed.ChainID = Int(31338)
			if VerifyMessage(address, changed, sid, 1, 4, ABIHash(N(token)), sig) == nil {
				t.Fatal("chain replay")
			}
			changed = domain
			changed.Contract = append([]byte{}, domain.Contract...)
			changed.Contract[0] = 1
			if VerifyMessage(address, changed, sid, 1, 4, ABIHash(N(token)), sig) == nil {
				t.Fatal("contract replay")
			}
			if VerifyMessage(address, domain, Int(124), 1, 4, ABIHash(N(token)), sig) == nil {
				t.Fatal("session replay")
			}
			bad := new(big.Int).Add(token, Int(1))
			if r.Accept(1, bad, sig) == nil {
				t.Fatal("wrong token")
			}
		}
		if e = r.Accept(i, token, sig); e != nil {
			t.Fatal(e)
		}
		if r.Accept(i, token, sig) == nil {
			t.Fatal("duplicate payment")
		}
		if e = VerifyPayment(chain.Anchor(), token, i, payment.Keccak256); e != nil {
			t.Fatal(e)
		}
	}
	if e = VerifyPayment(chain.Anchor(), chain.Anchor(), 0, payment.Keccak256); e != nil {
		t.Fatal(e)
	}
	if _, e = chain.Token(4); e == nil {
		t.Fatal("out of bounds")
	}
}
