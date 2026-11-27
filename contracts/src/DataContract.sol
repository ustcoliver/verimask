// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

contract DataContract {
    uint256 constant R = 21888242871839275222246405745257275088548364400416034343698204186575808495617;
    address public immutable owner;

    struct Root {
        uint256 batch;
        uint256 schema;
        uint256 value;
        uint256 uploaded;
        uint256 retired;
    }
    Root[] public records;
    mapping(uint256 => uint256) private latest;
    mapping(uint256 => bool) private used;

    constructor(address seller) {
        require(seller != address(0));
        owner = seller;
    }

    function register(uint256 batch, uint256 schema, uint256 root) external {
        require(msg.sender == owner, "owner");
        require(root < R && !used[root], "root");
        uint256 previous = latest[batch];
        if (previous != 0) records[previous - 1].retired = block.number;
        records.push(Root(batch, schema, root, block.number, 0));
        latest[batch] = records.length;
        used[root] = true;
    }

    function snapshot(uint256 cutoff) public view returns (uint256[] memory roots) {
        return snapshotAt(cutoff, false, 0);
    }

    function checkSnapshot(uint256 cutoff, uint256[] memory roots) public view returns (bytes32) {
        uint256[] memory actual = snapshot(cutoff);
        require(keccak256(abi.encode(actual)) == keccak256(abi.encode(roots)), "snapshot differs");
        return keccak256(abi.encode(address(this), cutoff, roots));
    }

    function schemaSnapshot(uint256 cutoff, uint256 schema) public view returns (uint256[] memory roots) {
        return snapshotAt(cutoff, true, schema);
    }

    function snapshotAt(uint256 cutoff, bool filterSchema, uint256 schema)
        private view returns (uint256[] memory roots)
    {
        require(cutoff < block.number, "finalized cutoff");
        roots = new uint256[](16);
        uint256 n;
        uint256 length = records.length;
        for (uint256 i; i < length; i++) {
            Root storage r = records[i];
            if ((filterSchema && r.schema != schema) || r.uploaded > cutoff) continue;
            uint256 retired = r.retired;
            if (retired != 0 && retired <= cutoff) continue;
            require(n < roots.length, "root count");
            roots[n++] = r.value;
        }
        require(n > 0, "root count");
        // The buffer is bounded by the maximum number of active roots.
        assembly ("memory-safe") { mstore(roots, n) }
    }

    function checkSnapshot(uint256 cutoff, uint256 schema, uint256[] memory roots) public view returns (bytes32) {
        require(
            keccak256(abi.encode(schemaSnapshot(cutoff, schema))) == keccak256(abi.encode(roots)),
            "schema snapshot differs"
        );
        return keccak256(abi.encode(address(this), cutoff, roots));
    }
}
