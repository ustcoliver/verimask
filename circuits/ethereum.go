package verimask

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"github.com/ustcoliver/verimask/payment"
	"math/big"
	"os"
	"strings"

	poseidon "github.com/consensys/gnark-crypto/ecc/bn254/fr/poseidon2"
	secpCurve "github.com/consensys/gnark-crypto/ecc/secp256k1"
	secp "github.com/consensys/gnark-crypto/ecc/secp256k1/ecdsa"
	secpFr "github.com/consensys/gnark-crypto/ecc/secp256k1/fr"
	groth "github.com/consensys/gnark/backend/groth16/bn254"
	"golang.org/x/crypto/sha3"
)

type ABIValue struct {
	Data    []byte
	Dynamic bool
}

func Word(n *big.Int) []byte { b := make([]byte, 32); n.FillBytes(b); return b }
func U(n uint64) ABIValue    { return ABIValue{Data: Word(Int(n))} }
func N(n *big.Int) ABIValue  { return ABIValue{Data: Word(n)} }
func B32(b []byte) ABIValue {
	if len(b) != 32 {
		panic("bytes32 length")
	}
	return ABIValue{Data: append([]byte{}, b...)}
}
func Address(b []byte) ABIValue {
	if len(b) != 20 {
		panic("address length")
	}
	r := make([]byte, 32)
	copy(r[12:], b)
	return ABIValue{Data: r}
}
func ABITuple(v ...ABIValue) ABIValue {
	head := 0
	dynamic := false
	for _, x := range v {
		if x.Dynamic {
			head += 32
			dynamic = true
		} else {
			head += len(x.Data)
		}
	}
	var h, t []byte
	for _, x := range v {
		if x.Dynamic {
			h = append(h, Word(Int(uint64(head+len(t))))...)
			t = append(t, x.Data...)
		} else {
			h = append(h, x.Data...)
		}
	}
	return ABIValue{Data: append(h, t...), Dynamic: dynamic}
}
func ABIArray(v ...ABIValue) ABIValue {
	t := ABITuple(v...)
	return ABIValue{Data: append(Word(Int(uint64(len(v)))), t.Data...), Dynamic: true}
}
func ABIBytes(b []byte) ABIValue {
	p := make([]byte, (len(b)+31)/32*32)
	copy(p, b)
	return ABIValue{Data: append(Word(Int(uint64(len(b)))), p...), Dynamic: true}
}
func ABIUintArray(v []*big.Int) ABIValue {
	a := make([]ABIValue, len(v))
	for i, n := range v {
		a[i] = N(n)
	}
	return ABIArray(a...)
}
func Keccak(b ...[]byte) []byte {
	h := sha3.NewLegacyKeccak256()
	for _, v := range b {
		h.Write(v)
	}
	return h.Sum(nil)
}
func ABIHash(v ...ABIValue) []byte { return Keccak(ABITuple(v...).Data) }
func Hex(b []byte) string          { return "0x" + hex.EncodeToString(b) }

// Ethereum key encoding is alpha G1, beta/gamma/delta G2 (imaginary first),
// followed by IC G1 points. Commitment-bearing gnark keys are not accepted.
func EthereumKey(s *Suite) ([]*big.Int, error) {
	vk, ok := s.GVK.(*groth.VerifyingKey)
	if s.Backend != "groth16" || !ok || len(vk.CommitmentKeys) != 0 {
		return nil, fmt.Errorf("generic verifier requires plain BN254 Groth16 key")
	}
	var out []*big.Int
	add := func(v interface{ BigInt(*big.Int) *big.Int }) { out = append(out, v.BigInt(new(big.Int))) }
	add(&vk.G1.Alpha.X)
	add(&vk.G1.Alpha.Y)
	add(&vk.G2.Beta.X.A1)
	add(&vk.G2.Beta.X.A0)
	add(&vk.G2.Beta.Y.A1)
	add(&vk.G2.Beta.Y.A0)
	add(&vk.G2.Gamma.X.A1)
	add(&vk.G2.Gamma.X.A0)
	add(&vk.G2.Gamma.Y.A1)
	add(&vk.G2.Gamma.Y.A0)
	add(&vk.G2.Delta.X.A1)
	add(&vk.G2.Delta.X.A0)
	add(&vk.G2.Delta.Y.A1)
	add(&vk.G2.Delta.Y.A0)
	for _, p := range vk.G1.K {
		add(&p.X)
		add(&p.Y)
	}
	return out, nil
}

// PaymentSender releases exactly the next preimage after a verified delivery.
// It keeps the seed private; only the current payment token is sent to DO.
type PaymentSender struct {
	chain   *PaymentChain
	sid     *big.Int
	domain  MessageDomain
	key     *secp.PrivateKey
	next    int
	history RoundHistory
}

func NewPaymentSender(chain *PaymentChain, sid *big.Int, domain MessageDomain, key *secp.PrivateKey) *PaymentSender {
	return &PaymentSender{chain: chain, sid: new(big.Int).Set(sid), domain: domain, key: key, next: 1}
}

// CheckRound must succeed before the buyer signs the proposal confirmation.
func (s *PaymentSender) CheckRound(v *VerifiedRound) error {
	if s == nil || s.chain == nil || v == nil || s.next > s.chain.rounds || v.request.PaymentAlgorithm != s.chain.Algorithm || v.request.Round != uint64(s.next) || compareVariables(v.request.SID, s.sid) != nil {
		return fmt.Errorf("payment release order/session")
	}
	previous, err := s.chain.Token(s.next - 1)
	if err != nil {
		return err
	}
	anchor, err := paymentToken(v.request.PaymentAnchor)
	expected, conversionErr := paymentToken(previous)
	if err != nil || conversionErr != nil || anchor != expected {
		return fmt.Errorf("payment request anchor differs from local chain")
	}
	return s.history.Check(v)
}

func (s *PaymentSender) Release(v *VerifiedRound, d RoundDelivery) (*big.Int, []byte, error) {
	if err := s.CheckRound(v); err != nil {
		return nil, nil, err
	}
	if err := v.CheckDelivery(d); err != nil {
		return nil, nil, err
	}
	token, err := s.chain.Token(s.next)
	if err != nil {
		return nil, nil, err
	}
	sig, err := SignMessage(s.key, s.domain, s.sid, uint64(s.next), 4, ABIHash(N(token)))
	if err != nil {
		return nil, nil, err
	}
	if err := s.history.Accept(v); err != nil {
		return nil, nil, err
	}
	s.next++
	return token, sig, nil
}

type PaymentReceiver struct {
	sid          *big.Int
	domain       MessageDomain
	buyer        []byte
	anchor       *big.Int
	next, rounds int
	algorithm    payment.Algorithm
}

func NewPaymentReceiver(sid, anchor *big.Int, domain MessageDomain, buyer []byte, rounds int, algorithm payment.Algorithm) *PaymentReceiver {
	return &PaymentReceiver{sid: new(big.Int).Set(sid), anchor: new(big.Int).Set(anchor), domain: domain, buyer: append([]byte{}, buyer...), next: 1, rounds: rounds, algorithm: algorithm}
}
func (r *PaymentReceiver) Accept(round int, token *big.Int, sig []byte) error {
	if r == nil || round != r.next || round > r.rounds {
		return fmt.Errorf("payment message order")
	}
	if err := VerifyPayment(r.anchor, token, 1, r.algorithm); err != nil {
		return err
	}
	if err := VerifyMessage(r.buyer, r.domain, r.sid, uint64(round), 4, ABIHash(N(token)), sig); err != nil {
		return err
	}
	r.anchor = new(big.Int).Set(token)
	r.next++
	return nil
}

// PaymentChain adapts full-width tokens to the protocol's uint256 ABI.
type PaymentChain struct {
	chain     *payment.Chain
	rounds    int
	Algorithm payment.Algorithm
}

const MaxPaymentRounds = payment.MaxRounds

func NewPaymentChain(rounds int, algorithm payment.Algorithm) (*PaymentChain, error) {
	c, err := payment.NewChain(algorithm, rounds)
	if err != nil {
		return nil, err
	}
	return &PaymentChain{chain: c, rounds: rounds, Algorithm: algorithm}, nil
}
func (c *PaymentChain) Anchor() *big.Int { a := c.chain.Anchor(); return new(big.Int).SetBytes(a[:]) }
func (c *PaymentChain) Token(round int) (*big.Int, error) {
	if round == 0 {
		return c.Anchor(), nil
	}
	t, err := c.chain.Token(round)
	if err != nil {
		return nil, err
	}
	return new(big.Int).SetBytes(t[:]), nil
}
func paymentToken(n *big.Int) (payment.Token, error) {
	var t payment.Token
	if n == nil || n.Sign() < 0 || n.BitLen() > 256 {
		return t, fmt.Errorf("noncanonical payment uint256")
	}
	n.FillBytes(t[:])
	return t, nil
}
func VerifyPayment(anchor, token *big.Int, round int, algorithm payment.Algorithm) error {
	if err := algorithm.Validate(); err != nil {
		return err
	}
	a, err := paymentToken(anchor)
	if err != nil {
		return err
	}
	t, err := paymentToken(token)
	if err != nil {
		return err
	}
	if round == 0 {
		if a != t {
			return fmt.Errorf("payment anchor differs")
		}
		return nil
	}
	return payment.Verify(algorithm, a, t, round)
}
func PaymentAssignment(algorithm payment.Algorithm, anchor, token *big.Int) (*payment.Circuit, error) {
	a, err := paymentToken(anchor)
	if err != nil {
		return nil, err
	}
	t, err := paymentToken(token)
	if err != nil {
		return nil, err
	}
	return payment.Assignment(algorithm, a, t)
}

type MessageDomain struct {
	ChainID  *big.Int
	Contract []byte
}

func (d MessageDomain) Digest(sid *big.Int, round, kind uint64, payload []byte) []byte {
	domain := ABIHash(B32(Keccak([]byte("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"))), B32(Keccak([]byte("VeriMask"))), B32(Keccak([]byte("1"))), N(d.ChainID), Address(d.Contract))
	message := ABIHash(B32(Keccak([]byte("Message(uint256 sid,uint256 round,uint256 kind,bytes32 payload)"))), N(sid), U(round), U(kind), B32(payload))
	return Keccak([]byte{0x19, 0x01}, domain, message)
}
func NewSigningKey() (*secp.PrivateKey, error) { return secp.GenerateKey(rand.Reader) }
func SigningKeyFromScalar(scalar *big.Int) (*secp.PrivateKey, error) {
	if scalar == nil || scalar.Sign() <= 0 || scalar.Cmp(secpFr.Modulus()) >= 0 {
		return nil, fmt.Errorf("signing scalar bounds")
	}
	var pub secpCurve.G1Affine
	pub.ScalarMultiplicationBase(scalar)
	raw := pub.RawBytes()
	key := new(secp.PrivateKey)
	_, err := key.SetBytes(append(raw[:], Word(scalar)...))
	return key, err
}
func SignerAddress(k *secp.PrivateKey) []byte { return Keccak(k.PublicKey.Bytes())[12:] }
func SignMessage(k *secp.PrivateKey, d MessageDomain, sid *big.Int, round, kind uint64, payload []byte) ([]byte, error) {
	v, r, s, e := k.SignForRecover(d.Digest(sid, round, kind, payload), nil)
	if e != nil {
		return nil, e
	}
	if v > 1 {
		return nil, fmt.Errorf("unsupported rare recovery ID")
	}
	return append(append(Word(r), Word(s)...), byte(v+27)), nil
}
func VerifyMessage(expected []byte, d MessageDomain, sid *big.Int, round, kind uint64, payload, sig []byte) error {
	if len(sig) != 65 || sig[64] < 27 || sig[64] > 28 {
		return fmt.Errorf("signature format")
	}
	r, s := new(big.Int).SetBytes(sig[:32]), new(big.Int).SetBytes(sig[32:64])
	order, _ := new(big.Int).SetString("115792089237316195423570985008687907852837564279074904382605163141518161494337", 10)
	if s.Sign() == 0 || s.Cmp(new(big.Int).Rsh(order, 1)) > 0 {
		return fmt.Errorf("noncanonical signature")
	}
	var p secp.PublicKey
	if e := p.RecoverFrom(d.Digest(sid, round, kind, payload), uint(sig[64]-27), r, s); e != nil {
		return e
	}
	if !bytes.Equal(Keccak(p.Bytes())[12:], expected) {
		return fmt.Errorf("wrong message signer")
	}
	return nil
}

// Solidity constants come from the pinned library, not a second parameter set.
func ExportPoseidonSolidity(path string) error {
	p := poseidon.NewParameters(2, 6, 50)
	var keys []byte
	for _, r := range p.RoundKeys {
		for _, k := range r {
			keys = append(keys, Word(k.BigInt(new(big.Int)))...)
		}
	}
	outputIV, err := Hash(TagOutput)
	if err != nil {
		return err
	}
	deliveryIV, err := Hash(tagDeliveryData)
	if err != nil {
		return err
	}
	sessionIV, err := Hash(0x564d0101)
	if err != nil {
		return err
	}
	source := `// SPDX-License-Identifier: MIT
// Generated by circuits.ExportPoseidonSolidity, not a gnark Solidity template.
// Parameters: gnark-crypto v0.22.0 BN254 Poseidon2 NewParameters(2, 6, 50).
// Upstream parameter implementation is Apache-2.0; see THIRD_PARTY_NOTICES.md.
pragma solidity ^0.8.28;
library Poseidon2 {
 uint256 internal constant R=21888242871839275222246405745257275088548364400416034343698204186575808495617;
 function pow5(uint256 x) private pure returns(uint256){uint256 y=mulmod(x,x,R);return mulmod(mulmod(y,y,R),x,R);}
 function compress(uint256 a,uint256 b) internal pure returns(uint256){require(a<R&&b<R,"field");bytes memory keys=hex"KEYS";uint256 sum=addmod(a,b,R);a=addmod(a,sum,R);uint256 c=addmod(b,sum,R);uint256 offset=0;
 for(uint256 i=0;i<56;i++){uint256 k;assembly{k:=mload(add(add(keys,32),offset))}offset+=32;a=pow5(addmod(a,k,R));if(i<3||i>=53){assembly{k:=mload(add(add(keys,32),offset))}offset+=32;c=pow5(addmod(c,k,R));sum=addmod(a,c,R);a=addmod(a,sum,R);c=addmod(c,sum,R);}else{sum=addmod(a,c,R);a=addmod(a,sum,R);c=addmod(addmod(c,c,R),sum,R);}}
 return addmod(c,b,R);}
 function hash(uint256 tag,uint256[] memory words) internal pure returns(uint256 h){
  // For fixed protocol tags, start at the state after compressing the tag into the zero IV.
  if(tag==0x564d0002)h=OUTPUT_IV;
  else if(tag==0x564d0100)h=DELIVERY_IV;
  else if(tag==0x564d0101)h=SESSION_IV;
  else h=compress(0,tag);
  for(uint256 i=0;i<words.length;i++)h=compress(h,words[i]);
 }
}
`
	replacements := strings.NewReplacer(
		"KEYS", hex.EncodeToString(keys),
		"OUTPUT_IV", outputIV.String(),
		"DELIVERY_IV", deliveryIV.String(),
		"SESSION_IV", sessionIV.String(),
	)
	return os.WriteFile(path, []byte(replacements.Replace(source)), 0600)
}
