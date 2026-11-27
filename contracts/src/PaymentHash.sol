// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

library PaymentHash {
    uint32 internal constant DOMAIN = 0x564d000c;

    function keccakChain(uint256 token, uint256 rounds) internal pure returns (uint256) {
        assembly ("memory-safe") {
            // Reuse scratch memory for the four-byte tag and 32-byte token.
            mstore(0, shl(224, DOMAIN))
            for { let i := 0 } lt(i, rounds) { i := add(i, 1) } {
                mstore(4, token)
                token := keccak256(0, 36)
            }
        }
        return token;
    }

    function sha256Chain(uint256 token, uint256 rounds) internal pure returns (uint256) {
        bytes memory input = abi.encodePacked(bytes4(DOMAIN), bytes32(0));
        for (uint256 i; i < rounds; ++i) {
            assembly ("memory-safe") {
                // Skip the bytes length and the four-byte tag.
                mstore(add(input, 36), token)
            }
            token = uint256(sha256(input));
        }
        return token;
    }
}
