# Proof generation and public-only verification

This component implements CH, joint RO and payment proof generation, key/proof
serialization and public-only verification over BN254 with Groth16 and PLONK.
For the complete synthetic multi-round example, see [the contract guide](contracts.md).

## Record identity and buyer session state

`VerifyRound` rejects repeated source records within a round. It uses the
session digest of the first requested field, whose leaf encoding binds schema,
dataset ID, record ID, object description, value and salt. The joint RO proof
binds the remaining fields to that record. Distinct records may have identical
returned values. Shared dataset attributes are not record identifiers.
Attribute-only requests have one result rather than a count of distinct records.

For multi-round delivery, retain buyer-owned history and check it before signing
each proposal confirmation. Use the same local file for every round:

```bash
go run ./cmd/round-verify --trusted buyer/trusted/request1.json \
  --proposal buyer/round1 --history buyer/history.json
go run ./cmd/round-verify --trusted buyer/trusted/request1.json \
  --proposal buyer/round1 --delivery buyer/delivered1.json \
  --history buyer/history.json
```

The first command checks without advancing history. The second checks delivery
and atomically records its identities. Continue with request2/round2/delivered2
and the same history file. A session starts at round one; skipped rounds,
configuration changes and previously delivered source records are rejected.
The CLI serializes access with a local lock. After a crash, inspect any retained
lock or temporary file and reconcile accepted deliveries with payment state
before recovery. Keep history on persistent local storage and protect it from
replacement or rollback. Do not obtain this file from the seller.
The CLI bounds JSON inputs, including history, to 16 MiB and reports an error
when that limit is exceeded; it does not silently truncate stored identities.

Without `--history`, the CLI checks one round and reports
`session_history_checked: false`; it cannot establish cross-round uniqueness.
The in-memory `PaymentSender.CheckRound` performs the corresponding check before
confirmation, while `Release` repeats it and advances state after valid delivery.
The sender also checks the request anchor against its own payment chain.
Attribute-only delivery is limited to a one-round session by this state check.

Identity here means a fixed endorsed leaf in the agreed root snapshot. This does
not detect an observation registered again with different IDs or salts, prove
that every matching record was returned, or implement an independently specified
record-ID selection. Such requirements need additional authenticated selection
rules. No record position or stable leaf hash is made public by this check.

## Linux environment

Use Go 1.26.8 to match the paper toolchain. A newer installed Go command can
select that exact version without replacing the installed distribution:

```bash
export GOTOOLCHAIN=go1.26.8
go version
go build ./...
go vet ./...
go test -count=1 ./...
```

Run commands from the repository root. Installations behind a proxy may need
session-specific proxy settings; no machine-specific proxy is embedded here.
The default relation tests use SCS, while proof tests exercise both actual
backends. To additionally check the data and payment relations with R1CS:

```bash
VERIMASK_TEST_BACKEND=r1cs go test -count=1 \
  -run 'Test(CHRelations|CHConstraintRejections|CanonicalBoundaries|MaskSemanticsAndOverflow|Conjunction|FourConditionBoundary|StringConjunction|ConjunctionPublicLengthRejected|JointAuthentication|PaymentRelations)$' \
  ./circuits ./payment
```

These are functional checks; their elapsed times are not benchmark results.

## Payment proof example

Generate a fresh Keccak-256 proof with local test setup:

```bash
go run ./cmd/proof-demo generate \
  --algorithm keccak256 --backend groth16 --out results/payment-keccak
```

The output directory must not exist. The command preserves a failed partial
directory with `complete: false` rather than overwriting an earlier run.

```text
results/payment-keccak/
  private/keys/        # Constraint system, proving key and verification key
  private/proof/       # Proof and full witness; seller-side only
  public/verifier/     # Verification key only
  public/proof/        # proof.bin and public.bin only
  public/files.json   # File lengths and SHA-256 checksums
  public/Verifier.sol # Exported verifier; contract acceptance is a separate step
  public/solidity-proof.json # Public proof and inputs in the exported ABI encoding
  trusted.json        # Synthetic buyer configuration for this example
  status.json
```

Verify in a separate process:

```bash
go run ./cmd/proof-demo verify \
  --bundle results/payment-keccak/public \
  --trusted results/payment-keccak/trusted.json
```

The verifier requires only the public bundle and the trusted configuration.
It does not load the constraint system, proving key, full witness or token.
Successful output contains `verified: true` and `public_inputs: 2`.

For SHA-256, generate a separate run with `--algorithm sha256`. Both algorithms
also support `--backend plonk`. All four algorithm/backend combinations are
covered by proof and serialization tests.

In this synthetic example the generator writes the buyer configuration. In an
actual application the buyer must independently authenticate the expected
algorithm, key reference and anchor. A checksum or `trusted.json` supplied by an
untrusted seller does not establish key or request authenticity. Keep the
`private/` directory private and transfer only the public materials.

## API and checks

- `circuits.TestSetup` compiles a supported circuit and performs local test setup.
  Groth16 keys are circuit-specific; PLONK uses the test-only `unsafekzg` SRS.
  No production ceremony is implemented.
- `Suite.Save` / `LoadSuite` preserve private proving state with versioned
  descriptors, profiles, byte lengths and SHA-256 checksums.
- `Suite.Prove` checks the assignment descriptor, generates a proof, and verifies
  it. `Proof.Save` includes the secret witness and is seller-side only.
- `Suite.SaveVerifier` exports the verification key and returns the reference
  that must be authenticated independently by the buyer.
- `Proof.SavePublic` exports only the proof and public witness.
- `LoadPublicVerifier` / `PublicVerifier.LoadProof` check the trusted descriptor,
  key digest, file set, exact lengths and canonical public encoding, then verify
  the proof with that public witness. Secret witness elements, field reduction
  and trailing bytes are rejected.
- `Proof.CHPublic` decodes the actual verified CH public vector for request
  checking. A cryptographically valid proof for another request still fails
  `CheckRequest` against the buyer's expected request.
- `payment.CheckPublicInputs` checks the verified high/low 128-bit limbs against
  the expected full-width anchor. It does not authenticate a session or signature.

The payment algorithm is bound to the compiled circuit, descriptor and hash
profile; it cannot be switched by changing an untrusted label. Groth16 payment
circuits use SHA-256 consistently for commitment HashToField in proving,
verification and Solidity export. This is separate from selecting SHA-256 or
Keccak-256 as the payment hash itself. Data circuits retain Poseidon2 and their
existing encoding and relation versions.

The full round protocol also checks signed messages, delivery state and shared
contracts. A standalone payment proof is only one part of those checks.
