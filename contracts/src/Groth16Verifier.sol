// SPDX-License-Identifier: MIT
// Project generic verifier adapter for plain gnark BN254 keys and Ethereum
// ECADD/ECMUL/pairing precompiles. This is separate from gnark's generated
// Solidity verifier templates; their retained notices apply to PlonkVerifier.sol.
pragma solidity ^0.8.28;

// One verifier for plain BN254 Groth16 keys. Key membership is checked before
// proof verification; malformed calls are never treated as a seller fault.
contract Groth16Verifier {
    uint256 constant P = 21888242871839275222246405745257275088696311157297823662689037894645226208583;
    uint256 constant R = 21888242871839275222246405745257275088548364400416034343698204186575808495617;
    // Ethereum BN254 pairing charges 45,000 plus 34,000 for each of the four pairs.
    uint256 constant PAIRING_GAS = 181000;
    error KeyBinding();
    error InsufficientVerificationGas();

    function requireCallGas(uint256 forwarded) private view {
        // Reserve EIP-150 headroom, call overhead and the post-call result check.
        // An underfunded precompile must not become a seller-invalid proof.
        if (gasleft() < forwarded + (forwarded + 62) / 63 + 5000) revert InsufficientVerificationGas();
    }

    function keyHash(uint256[] memory key) public pure returns (bytes32) {
        return keccak256(abi.encode(key));
    }

    function member(bytes32 root, bytes32 id, uint256[] memory key, bytes32[] memory path, uint256 index)
        public
        pure
        returns (bool)
    {
        if (path.length > 16 || index >> path.length != 0) return false;
        bytes32 h = keccak256(abi.encode(id, keyHash(key)));
        for (uint256 i; i < path.length; i++) {
            h = index & 1 == 0 ? keccak256(abi.encodePacked(h, path[i])) : keccak256(abi.encodePacked(path[i], h));
            index >>= 1;
        }
        return h == root;
    }

    function verifyBound(
        bytes32 root,
        bytes32 id,
        uint256[] memory key,
        bytes32[] memory path,
        uint256 index,
        bytes memory proof,
        uint256[] memory inputs
    ) external view returns (bool) {
        if (!member(root, id, key, path, index)) revert KeyBinding();
        return verify(key, proof, inputs);
    }

    function verify(uint256[] memory key, bytes memory proof, uint256[] memory inputs) public view returns (bool) {
        if (inputs.length > 256 || key.length != 16 + 2 * inputs.length || proof.length != 256) return false;
        for (uint256 i; i < inputs.length; i++) {
            if (inputs[i] >= R) return false;
        }
        for (uint256 i; i < key.length; i++) {
            if (key[i] >= P) return false;
        }
        uint256[2] memory sum = [key[14], key[15]];
        for (uint256 i; i < inputs.length; i++) {
            uint256[3] memory m = [key[16 + i * 2], key[17 + i * 2], inputs[i]];
            uint256[2] memory point;
            bool ok;
            requireCallGas(10000);
            assembly ("memory-safe") { ok := staticcall(10000, 7, m, 96, point, 64) }
            if (!ok) return false;
            uint256[4] memory a = [sum[0], sum[1], point[0], point[1]];
            requireCallGas(1000);
            assembly ("memory-safe") { ok := staticcall(1000, 6, a, 128, sum, 64) }
            if (!ok) return false;
        }
        uint256[24] memory pair;
        for (uint256 i; i < 8; i++) {
            uint256 v;
            assembly ("memory-safe") { v := mload(add(add(proof, 32), mul(i, 32))) }
            if (v >= P) return false;
            if (i < 6) pair[i] = v;
            else pair[18 + i - 6] = v;
        }
        pair[6] = key[0];
        pair[7] = key[1] == 0 ? 0 : P - key[1];
        for (uint256 i; i < 4; i++) {
            pair[8 + i] = key[2 + i];
        }
        pair[12] = sum[0];
        pair[13] = sum[1] == 0 ? 0 : P - sum[1];
        for (uint256 i; i < 4; i++) {
            pair[14 + i] = key[6 + i];
        }
        pair[19] = pair[19] == 0 ? 0 : P - pair[19];
        for (uint256 i; i < 4; i++) {
            pair[20 + i] = key[10 + i];
        }
        uint256[1] memory result;
        bool success;
        requireCallGas(PAIRING_GAS);
        assembly ("memory-safe") { success := staticcall(PAIRING_GAS, 8, pair, 768, result, 32) }
        return success && result[0] == 1;
    }
}
