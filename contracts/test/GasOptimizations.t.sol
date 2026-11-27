// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

import "forge-std/Test.sol";
import "../src/DataContract.sol";
import "../src/Poseidon2.sol";

contract GasOptimizationsTest is Test {
    function testPoseidonInitialStatesMatchCompression() public pure {
        uint256[4] memory tags = [uint256(0x564d0002), 0x564d0100, 0x564d0101, 0x564d0001];
        uint256[] memory empty = new uint256[](0);
        uint256[] memory words = new uint256[](2);
        words[1] = 123;
        for (uint256 i; i < tags.length; i++) {
            uint256 initial = Poseidon2.compress(0, tags[i]);
            assertEq(Poseidon2.hash(tags[i], empty), initial);
            assertEq(Poseidon2.hash(tags[i], words), Poseidon2.compress(Poseidon2.compress(initial, 0), 123));
        }
    }

    function testSnapshotBoundsAndRegistrationOrder() public {
        DataContract dc = new DataContract(address(this));
        vm.roll(10);
        vm.expectRevert("root count");
        dc.schemaSnapshot(9, 1);
        for (uint256 i; i < 16; i++) {
            dc.register(i, 1, i);
        }
        vm.roll(11);
        dc.register(0, 1, 16);
        dc.register(16, 2, 17);
        vm.roll(12);

        uint256[] memory oldRoots = dc.snapshot(10);
        uint256[] memory newRoots = dc.schemaSnapshot(11, 1);
        assertEq(oldRoots.length, 16);
        assertEq(newRoots.length, 16);
        for (uint256 i; i < oldRoots.length; i++) {
            assertEq(oldRoots[i], i);
            assertEq(newRoots[i], i + 1);
        }
        assertEq(dc.checkSnapshot(11, 1, newRoots), keccak256(abi.encode(address(dc), uint256(11), newRoots)));
        vm.expectRevert("root count");
        dc.snapshot(11);
        vm.expectRevert("schema snapshot differs");
        dc.checkSnapshot(11, 1, oldRoots);
    }
}
