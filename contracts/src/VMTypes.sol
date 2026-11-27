// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

library VMTypes {
    struct Request {
        uint256[] roots;
        bytes32[] ids;
        uint256[][] rules;
        uint256[][] segments;
        uint256[][] shifts;
        uint256[] metas;
        uint256[][] widths;
        uint256[] arities;
        bytes32 roID;
        bytes32 pcID;
        uint256[] counts;
    }

    struct ProofCall {
        bytes32 id;
        uint256[] key;
        bytes32[] path;
        uint256 position;
        bytes proof;
        uint256[] inputs;
    }

    struct Evidence {
        ProofCall[] ch;
        ProofCall[] ro;
        ProofCall pc;
    }

    struct Message {
        uint256 sid;
        uint256 round;
        uint256 dataHash;
        bytes32 evidenceHash;
        bytes32 commitmentsHash;
        uint256 deliveryDue;
        uint256 previousToken;
    }

    struct Delivery {
        uint256[][] values;
        uint256[] openings;
    }

    struct Params {
        address owner;
        address buyer;
        address dc;
        bytes32 requestHeaderHash;
        bytes32 rootHash;
        bytes32 vkRoot;
        bytes32 partitionHash;
        uint256 cutoff;
        uint256 nonce;
        uint256 rounds;
        uint256 price;
        uint256 deposit;
        uint256 disputeBudget;
        uint256 anchor;
        uint256 rDO;
        uint256 rDR;
        uint256 confirmDeadline;
        uint256 expiry;
        uint256 deliveryWindow;
        uint256 closeWindow;
    }
}
