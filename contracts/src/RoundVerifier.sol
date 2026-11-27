// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;
import "./VMTypes.sol";
import "./Groth16Verifier.sol";
import "./Poseidon2.sol";
import "./PaymentHash.sol";

contract PoseidonHasher {
    function hash(uint256 tag, uint256[] memory words) external pure returns (uint256) {
        return Poseidon2.hash(tag, words);
    }

    function payment(uint256 x) external pure virtual returns (uint256) {
        return PaymentHash.keccakChain(x, 1);
    }

    function usesSHA256() external pure virtual returns (bool) {
        return false;
    }
}

contract SHA256Hasher is PoseidonHasher {
    function payment(uint256 x) external pure override returns (uint256) {
        return PaymentHash.sha256Chain(x, 1);
    }

    function usesSHA256() external pure override returns (bool) {
        return true;
    }
}

contract RoundVerifier {
    Groth16Verifier public immutable verifier;
    PoseidonHasher public immutable hasher;

    address public immutable paymentVerifier;
    bytes32 public immutable paymentID;
    bytes32 public immutable paymentKeyHash;

    constructor(Groth16Verifier v, PoseidonHasher h, address pv, bytes32 id, bytes32 keyHash) {
        require(pv.code.length > 0, "payment verifier");
        paymentVerifier = pv;
        paymentID = id;
        paymentKeyHash = keyHash;
        verifier = v;
        hasher = h;
    }

    function requestHash(VMTypes.Request memory r) public pure returns (bytes32) {
        return keccak256(abi.encode(r));
    }

    function requestHeaderHash(VMTypes.Request memory r) public pure returns (bytes32) {
        r.counts = new uint256[](0);
        return requestHash(r);
    }

    function matchesCreationRequest(VMTypes.Request memory r, bytes32 headerHash) external view returns (bool) {
        return shape(r, 0) && requestHash(r) == headerHash;
    }

    function matchesRequest(
        VMTypes.Request memory r,
        bytes32 headerHash,
        bytes32 partitionHash,
        uint256 rounds
    ) external pure returns (bool) {
        return validPartition(r.counts, rounds) && keccak256(abi.encode(r.counts)) == partitionHash
            && requestHeaderHash(r) == headerHash;
    }

    function matchesOpenedRequest(VMTypes.Request memory r, VMTypes.Params calldata p, uint64 schema)
        external
        view
        returns (bool)
    {
        return shape(r, p.rounds)
            && uint64(r.metas[0] >> 116) == schema
            && keccak256(abi.encode(p.dc, p.cutoff, r.roots)) == p.rootHash
            && keccak256(abi.encode(r.counts)) == p.partitionHash
            && requestHeaderHash(r) == p.requestHeaderHash;
    }

    function evidenceHash(VMTypes.Evidence memory e) public pure returns (bytes32) {
        return keccak256(abi.encode(e));
    }

    function commitmentsHash(VMTypes.Evidence memory e) public pure returns (bytes32) {
        uint256[] memory c = new uint256[](e.ch.length);
        for (uint256 i; i < c.length; i++) {
            if (e.ch[i].inputs.length < 4) return bytes32(0);
            c[i] = e.ch[i].inputs[3];
        }
        return keccak256(abi.encode(c));
    }

    function matchesEvidence(VMTypes.Evidence memory e, bytes32 evidenceDigest, bytes32 commitmentsDigest)
        external pure returns (bool)
    {
        return evidenceHash(e) == evidenceDigest && commitmentsHash(e) == commitmentsDigest;
    }

    function validPartition(uint256[] memory counts, uint256 rounds) private pure returns (bool) {
        if (counts.length != rounds) return false;
        for (uint256 i; i < rounds; i++) {
            if (counts[i] == 0 || counts[i] > 1024) return false;
        }
        return true;
    }

    function shape(VMTypes.Request memory r, uint256 rounds) public view returns (bool) {
        uint256 k = r.ids.length;
        if (r.pcID != paymentID) return false;
        if (
            k == 0 || k > 32 || r.roots.length == 0 || r.roots.length > 16 || !validPartition(r.counts, rounds)
                || r.rules.length != k || r.segments.length != k || r.shifts.length != k || r.metas.length != k
                || r.widths.length != k || r.arities.length != k
        ) return false;
        for (uint256 i; i < k; i++) {
            if (
                (r.metas[i] >> 180) != 2
                    || ((r.metas[i] >> 116) & type(uint64).max) != ((r.metas[0] >> 116) & type(uint64).max)
            ) {
                return false;
            }
            uint256 n = r.segments[i].length;
            if (n == 0 || n > 4 || r.shifts[i].length != n || r.arities[i] > 2) return false;
            uint256 length;
            for (uint256 j; j < n; j++) {
                if (r.segments[i][j] < 5 || r.shifts[i][j] > 120) return false;
                length += r.segments[i][j];
            }
            if (length != r.rules[i].length) return false;
            uint256 t = (r.metas[i] >> 36) & 255;
            uint256 cap = (r.metas[i] >> 29) & 127;
            if (t == 1) {
                if (r.widths[i].length != 2 || r.widths[i][0] != 64 || r.widths[i][1] != 1) return false;
            } else if (t == 2) {
                if (cap == 0 || cap > 64 || r.widths[i].length != cap + 1 || r.widths[i][0] != 7) return false;
                for (uint256 j = 1; j <= cap; j++) {
                    if (r.widths[i][j] != 8) return false;
                }
            } else {
                return false;
            }
        }
        return true;
    }

    function bound(bytes32 root, VMTypes.ProofCall memory p, bytes32 id) private view {
        require(p.id == id && verifier.member(root, p.id, p.key, p.path, p.position), "key binding");
    }

    function valid(VMTypes.ProofCall memory p) private view returns (bool) {
        return verifier.verify(p.key, p.proof, p.inputs);
    }

    function checkPaymentProof(VMTypes.ProofCall memory p, uint256 previous, bytes32 vkRoot)
        public view returns (bool)
    {
        bound(vkRoot, p, paymentID);
        require(keccak256(abi.encode(p.key)) == paymentKeyHash, "payment key");
        if (p.inputs.length != 2 || p.inputs[0] != previous >> 128 || p.inputs[1] != uint128(previous)) return false;
        uint256[2] memory inputs = [p.inputs[0], p.inputs[1]];
        (bool ok,) = paymentVerifier.staticcall(abi.encodeWithSignature("verifyProof(bytes,uint256[2])", p.proof, inputs));
        return ok;
    }

    function checkProofs(
        VMTypes.Request memory r,
        VMTypes.Evidence memory e,
        uint256 sid,
        uint256 tau,
        uint256 round,
        uint256 previous,
        bytes32 vkRoot
    ) public view returns (bool) {
        uint256 k = r.ids.length;
        require(round > 0 && round <= r.counts.length, "round");
        // A mismatched caller-supplied key cannot be converted into seller blame.
        for (uint256 i; i < e.ch.length; i++) {
            bound(vkRoot, e.ch[i], r.ids[i % k]);
        }
        for (uint256 i; i < e.ro.length; i++) {
            bound(vkRoot, e.ro[i], r.roID);
        }
        require(r.pcID == paymentID && checkPaymentProof(e.pc, previous, vkRoot), "buyer PC");
        if (e.ch.length != r.counts[round - 1] * k || e.ro.length != r.counts[round - 1]) return false;
        if (!uniqueRecords(r, e)) return false;
        for (uint256 row; row < e.ro.length; row++) {
            uint256[] memory ri = e.ro[row].inputs;
            if (ri.length != 1 + k + r.roots.length || ri[0] != tau || !valid(e.ro[row])) return false;
            for (uint256 j; j < r.roots.length; j++) {
                if (ri[1 + k + j] != r.roots[j]) return false;
            }
            for (uint256 slot; slot < k; slot++) {
                uint256 index = row * k + slot;
                uint256[] memory ci = e.ch[index].inputs;
                if (ci.length != r.rules[slot].length || !valid(e.ch[index])) return false;
                uint256 start;
                for (uint256 part; part < r.segments[slot].length; part++) {
                    if (
                        ci[start] != sid || ci[start + 1] != tau || ci[start + 2] != ri[1 + slot]
                            || ci[start + 3] != ci[3]
                    ) return false;
                    uint256 shift = r.shifts[slot][part];
                    uint256 context = (round << (64 + shift)) + (index << shift);
                    for (uint256 j = 4; j < r.segments[slot][part]; j++) {
                        uint256 expected = r.rules[slot][start + j];
                        if (j == 4) expected += context;
                        if (ci[start + j] != expected) return false;
                    }
                    start += r.segments[slot][part];
                }
            }
        }
        return true;
    }

    // Identity is the first requested FIELD's existing session digest. Repeated
    // attributes are legitimate; equal business values do not imply equal leaves.
    // Cross-round uniqueness is checked by the buyer before signing confirmation.
    // This helper is not a proof verifier: checkProofs authenticates all inputs.
    function uniqueRecords(VMTypes.Request memory r, VMTypes.Evidence memory e) public pure returns (bool) {
        uint256 slot;
        while (slot < r.metas.length && ((r.metas[slot] >> 108) & 255) != 1) slot++;
        if (slot == r.metas.length) return e.ro.length == 1;
        for (uint256 row; row < e.ro.length; row++) {
            if (e.ro[row].inputs.length <= 1 + slot) return false;
            for (uint256 previous; previous < row; previous++) {
                if (e.ro[row].inputs[1 + slot] == e.ro[previous].inputs[1 + slot]) return false;
            }
        }
        return true;
    }

    function pack(uint256[] memory v, uint256[] memory widths) public pure returns (uint256[] memory out) {
        require(v.length == widths.length, "packing shape");
        out = new uint256[](v.length);
        uint256 n;
        uint256 bits;
        uint256 a;
        for (uint256 i; i < v.length; i++) {
            require(widths[i] > 0 && widths[i] <= 128 && v[i] < (uint256(1) << widths[i]), "packed value");
            if (bits + widths[i] > 248) {
                out[n++] = a;
                a = 0;
                bits = 0;
            }
            a = (a << widths[i]) + v[i];
            bits += widths[i];
        }
        if (bits != 0) out[n++] = a;
        assembly ("memory-safe") { mstore(out, n) }
    }

    function canonical(uint256[] memory values, uint256 start, uint256[] memory widths) private pure returns (bool) {
        if (widths.length == 2) {
            uint256 magnitude = values[start];
            uint256 sign = values[start + 1];
            return sign == 0
                ? magnitude < (uint256(1) << 63)
                : sign == 1 && magnitude > 0 && magnitude <= (uint256(1) << 63);
        }
        uint256 length = values[start];
        if (length >= widths.length) return false;
        for (uint256 j = 1; j < widths.length; j++) {
            if (values[start + j] > 255 || (j > length && values[start + j] != 0)) return false;
        }
        return true;
    }

    function outputHash(
        uint256 meta,
        uint256[] memory widths,
        VMTypes.Message memory m,
        uint256 index,
        uint256[] memory values,
        uint256 opening
    ) private view returns (uint256) {
        uint256[] memory payload = new uint256[](3 + values.length);
        uint256[] memory sizes = new uint256[](payload.length);
        payload[0] = m.round;
        sizes[0] = 64;
        payload[1] = index;
        sizes[1] = 64;
        for (uint256 j; j < values.length; j++) {
            payload[2 + j] = values[j];
            sizes[2 + j] = widths[j % widths.length];
        }
        payload[payload.length - 1] = opening;
        sizes[sizes.length - 1] = 128;
        uint256[] memory packed = pack(payload, sizes);
        uint256[] memory output = new uint256[](2 + packed.length);
        output[0] = meta;
        output[1] = m.sid;
        for (uint256 j; j < packed.length; j++) {
            output[2 + j] = packed[j];
        }
        return hasher.hash(0x564d0002, output);
    }

    function businessWords(VMTypes.Request memory r, uint256 count, VMTypes.Delivery memory d)
        private
        pure
        returns (uint256[] memory words)
    {
        uint256 k = r.ids.length;
        words = new uint256[](4 + count * (1 + k * 9));
        uint256 n = 4;
        words[0] = 1;
        words[1] = 2;
        words[2] = count;
        words[3] = k;
        for (uint256 row; row < count; row++) {
            words[n++] = row;
            for (uint256 slot; slot < k; slot++) {
                uint256 index = row * k + slot;
                words[n++] = index;
                words[n++] = r.metas[slot];
                words[n++] = r.arities[slot];
                for (uint256 a; a < r.arities[slot]; a++) {
                    uint256 width = r.widths[slot].length;
                    uint256[] memory value = new uint256[](width);
                    for (uint256 j; j < width; j++) {
                        value[j] = d.values[index][a * width + j];
                    }
                    uint256[] memory packed = pack(value, r.widths[slot]);
                    for (uint256 j; j < packed.length; j++) {
                        words[n++] = packed[j];
                    }
                }
            }
        }
        assembly ("memory-safe") { mstore(words, n) }
    }

    function checkData(
        VMTypes.Request memory r,
        VMTypes.Message memory m,
        VMTypes.Evidence memory e,
        VMTypes.Delivery memory d
    ) public view returns (bool) {
        uint256 k = r.ids.length;
        uint256 count = r.counts[m.round - 1];
        if (d.values.length != count * k || d.openings.length != count * k || e.ch.length != count * k) return false;
        for (uint256 index; index < d.values.length; index++) {
            uint256 slot = index % k;
            uint256 width = r.widths[slot].length;
            if (
                d.values[index].length != r.arities[slot] * width || d.openings[index] >= (uint256(1) << 128)
                    || e.ch[index].inputs.length < 4
            ) return false;
            for (uint256 a; a < r.arities[slot]; a++) {
                if (!canonical(d.values[index], a * width, r.widths[slot])) return false;
            }
            if (
                outputHash(r.metas[slot], r.widths[slot], m, index, d.values[index], d.openings[index])
                    != e.ch[index].inputs[3]
            ) return false;
        }
        return hasher.hash(0x564d0100, businessWords(r, count, d)) == m.dataHash;
    }
}
