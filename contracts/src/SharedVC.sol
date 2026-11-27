// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;
import "./DataContract.sol";
import "./RoundVerifier.sol";
import "./PaymentHash.sol";

contract SharedVC {
    uint256 constant R = 21888242871839275222246405745257275088548364400416034343698204186575808495617;
    uint256 constant HALF_N = 0x7fffffffffffffffffffffffffffffff5d576e7357a4501ddfe92f46681b20a0;
    RoundVerifier public immutable checker;
    bool private immutable paymentUsesSHA256;
    bytes32 constant MESSAGE = keccak256("Message(uint256 sid,uint256 round,uint256 kind,bytes32 payload)");
    enum Phase {
        Unused,
        Pending,
        Active,
        Closing,
        Closed
    }

    struct StoredParams {
        address owner;
        uint16 rounds;
        address buyer;
        uint256 price;
        uint256 deposit;
        uint256 anchor;
        uint256 confirmDeadline;
        uint256 expiry;
        uint256 closeWindow;
    }

    struct Session {
        StoredParams params;
        bytes32 theta;
        Phase phase;
        uint16 paid;
        bool punished;
        uint64 schema;
        uint256 closeAt;
    }
    mapping(uint256 => Session) private sessions;
    mapping(address => uint256) public nonces;
    mapping(address => uint256) public credits;
    event Created(uint256 indexed sid, address owner, address buyer);
    event Closed(uint256 indexed sid, uint256 paid, bool punished);
    event Decided(uint256 indexed sid, bool punished, uint256 closeAt);

    constructor(RoundVerifier c) {
        checker = c;
        paymentUsesSHA256 = c.hasher().usesSHA256();
    }

    function state(uint256 sid) external view returns (Phase, uint256, uint256) {
        Session storage s = sessions[sid];
        return (s.phase, s.paid, s.closeAt);
    }

    function params(uint256 sid, VMTypes.Params calldata fullParams)
        external
        view
        returns (VMTypes.Params memory, uint256, bytes32)
    {
        Session storage s = sessions[sid];
        uint256 tau = checkSessionParams(s, sid, fullParams);
        return (fullParams, tau, s.theta);
    }

    function checkSessionParams(Session storage s, uint256 sid, VMTypes.Params calldata p)
        private
        view
        returns (uint256 tau)
    {
        require(s.phase != Phase.Unused && sessionID(p) == sid, "session parameters");
        tau = tauFor(sid, p);
        require(s.theta == keccak256(abi.encode(p, tau)), "session parameters");
    }

    function sessionCommitment(uint256 sid) external view returns (bytes32) {
        return sessions[sid].theta;
    }

    function sessionID(VMTypes.Params memory p) public view returns (uint256) {
        return uint256(keccak256(abi.encode(block.chainid, address(this), p))) % R;
    }

    function tauFor(uint256 sid, VMTypes.Params memory p) public view returns (uint256) {
        uint256[] memory w = new uint256[](3);
        w[0] = sid;
        w[1] = p.rDO;
        w[2] = p.rDR;
        return checker.hasher().hash(0x564d0101, w);
    }

    function thetaFor(VMTypes.Params memory p) external view returns (bytes32) {
        return keccak256(abi.encode(p, tauFor(sessionID(p), p)));
    }

    function create(VMTypes.Params memory p, uint256[] calldata roots, uint64 schema, uint256 proposedTau)
        external
        payable
        returns (uint256 sid)
    {
        require(
            p.owner == msg.sender && p.buyer != address(0) && p.buyer != p.owner && p.dc != address(0), "participants"
        );
        require(p.nonce == nonces[msg.sender]++, "nonce");
        require(
            p.rounds > 0 && p.rounds <= 1024 && p.price > 0 && p.deposit >= p.price + p.disputeBudget
                && msg.value == p.deposit,
            "deposit"
        );
        require(p.rDO < (uint256(1) << 128) && p.rDR < (uint256(1) << 128) && proposedTau < R, "parameters");
        require(
            p.confirmDeadline > block.timestamp && p.expiry > p.confirmDeadline && p.deliveryWindow > 0
                && p.closeWindow >= p.deliveryWindow,
            "deadlines"
        );
        require(
            DataContract(p.dc).owner() == p.owner && DataContract(p.dc).checkSnapshot(p.cutoff, schema, roots) == p.rootHash,
            "DC"
        );
        sid = sessionID(p);
        require(sid != 0 && sessions[sid].phase == Phase.Unused, "session used");
        Session storage s = sessions[sid];
        s.params = StoredParams({
            owner: p.owner,
            rounds: uint16(p.rounds),
            buyer: p.buyer,
            price: p.price,
            deposit: p.deposit,
            anchor: p.anchor,
            confirmDeadline: p.confirmDeadline,
            expiry: p.expiry,
            closeWindow: p.closeWindow
        });
        s.theta = keccak256(abi.encode(p, proposedTau));
        s.phase = Phase.Pending;
        s.schema = schema;
        emit Created(sid, p.owner, p.buyer);
    }

    function confirm(uint256 sid, bytes32 expected) external payable {
        Session storage s = sessions[sid];
        require(
            s.phase == Phase.Pending && msg.sender == s.params.buyer && block.timestamp <= s.params.confirmDeadline,
            "confirmation"
        );
        require(expected == s.theta && msg.value == s.params.price * s.params.rounds, "funds/configuration");
        s.phase = Phase.Active;
    }

    function digest(uint256 sid, uint256 round, uint256 kind, bytes32 payload) public view returns (bytes32) {
        bytes32 domain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("VeriMask"),
                keccak256("1"),
                block.chainid,
                address(this)
            )
        );
        return keccak256(abi.encodePacked(hex"1901", domain, keccak256(abi.encode(MESSAGE, sid, round, kind, payload))));
    }

    function signer(uint256 sid, uint256 round, uint256 kind, bytes32 payload, bytes memory sig)
        public
        view
        returns (address)
    {
        require(sig.length == 65, "signature length");
        bytes32 r;
        bytes32 ss;
        uint8 v;
        assembly ("memory-safe") {
            r := mload(add(sig, 32))
            ss := mload(add(sig, 64))
            v := byte(0, mload(add(sig, 96)))
        }
        require((v == 27 || v == 28) && uint256(ss) > 0 && uint256(ss) <= HALF_N, "signature encoding");
        address a = ecrecover(digest(sid, round, kind, payload), v, r, ss);
        require(a != address(0), "signature recovery");
        return a;
    }

    function signed(address a, uint256 sid, uint256 round, uint256 kind, bytes32 payload, bytes memory sig)
        private
        view
    {
        require(signer(sid, round, kind, payload, sig) == a, "message signer");
    }

    function messageHash(VMTypes.Message memory m) public pure returns (bytes32) {
        return keccak256(abi.encode(m));
    }

    function deliveryHash(VMTypes.Message memory m, VMTypes.Delivery memory d) public pure returns (bytes32) {
        return deliveryHash(messageHash(m), d);
    }

    function deliveryHash(bytes32 proposalHash, VMTypes.Delivery memory d) private pure returns (bytes32) {
        return keccak256(abi.encode(proposalHash, keccak256(abi.encode(d))));
    }

    function validPayment(uint256 anchor, uint256 token, uint256 round) public view returns (bool) {
        if (round > 1024) return false;
        uint256 computed = paymentUsesSHA256 ? PaymentHash.sha256Chain(token, round) : PaymentHash.keccakChain(token, round);
        return computed == anchor;
    }

    function live(Session storage s) private view {
        require(
            s.phase == Phase.Active || (s.phase == Phase.Closing && block.timestamp <= s.closeAt), "session inactive"
        );
    }

    function verifyToken(Session storage s, uint256 sid, uint256 round, uint256 token, bytes memory sig) private {
        require(round <= s.params.rounds && validPayment(s.params.anchor, token, round), "payment chain");
        if (round > 0) signed(s.params.buyer, sid, round, 4, keccak256(abi.encode(token)), sig);
        if (round > s.paid) s.paid = uint16(round);
    }

    function authenticate(
        Session storage s,
        VMTypes.Request memory request,
        VMTypes.Message memory m,
        VMTypes.Evidence memory evidence,
        bytes memory proposalSig,
        bytes memory pcSig,
        bytes memory previousSig,
        VMTypes.Params calldata p,
        bool claimingPayment
    ) private returns (uint256 tau, bytes32 proposalHash) {
        live(s);
        if (claimingPayment) {
            require(m.round > s.paid && m.round <= s.params.rounds, "round context");
        } else {
            require(!s.punished, "dispute decided");
            require(m.round >= 1 && m.round <= s.params.rounds, "round context");
        }
        tau = checkSessionParams(s, m.sid, p);
        require(m.deliveryDue <= s.params.expiry && m.deliveryDue >= s.params.confirmDeadline, "round context");
        require(
            checker.matchesOpenedRequest(request, p, s.schema)
                && checker.matchesEvidence(evidence, m.evidenceHash, m.commitmentsHash),
            "message contents"
        );
        proposalHash = messageHash(m);
        signed(s.params.owner, m.sid, m.round, 0, proposalHash, proposalSig);
        signed(s.params.buyer, m.sid, m.round, 3, keccak256(abi.encode(evidence.pc)), pcSig);
        verifyToken(s, m.sid, m.round - 1, m.previousToken, previousSig);
    }

    function recordPayment(uint256 sid, uint256 round, uint256 token, bytes memory sig) public {
        Session storage s = sessions[sid];
        live(s);
        require(msg.sender == s.params.owner && round > s.paid, "payment caller/order");
        verifyToken(s, sid, round, token, sig);
    }

    function startClose(uint256 sid) external {
        Session storage s = sessions[sid];
        if (s.phase == Phase.Pending) {
            require(msg.sender == s.params.owner && block.timestamp > s.params.confirmDeadline, "pending close");
            s.phase = Phase.Closed;
            credits[s.params.owner] += s.params.deposit;
            emit Closed(sid, 0, false);
            return;
        }
        require(
            s.phase == Phase.Active
                && (msg.sender == s.params.owner
                    || (msg.sender == s.params.buyer && block.timestamp > s.params.expiry)),
            "close caller/time"
        );
        s.phase = Phase.Closing;
        s.closeAt = block.timestamp + s.params.closeWindow;
    }

    function finishClose(uint256 sid) external {
        Session storage s = sessions[sid];
        require(
            s.phase == Phase.Closing && block.timestamp > s.closeAt
                && (msg.sender == s.params.owner || msg.sender == s.params.buyer),
            "close deadline"
        );
        distribute(sid, s, s.punished);
    }

    function close(uint256 sid, Session storage s, bool punish) private {
        require(s.phase != Phase.Closed, "closed");
        if (punish) s.punished = true;
        s.phase = Phase.Closing;
        s.closeAt = block.timestamp + s.params.closeWindow;
        emit Decided(sid, s.punished, s.closeAt);
    }

    function distribute(uint256 sid, Session storage s, bool punished) private {
        require(s.phase != Phase.Closed && s.paid <= s.params.rounds, "closed");
        s.phase = Phase.Closed;
        credits[s.params.owner] += s.paid * s.params.price + (punished ? 0 : s.params.deposit);
        credits[s.params.buyer] += (s.params.rounds - s.paid) * s.params.price + (punished ? s.params.deposit : 0);
        emit Closed(sid, s.paid, punished);
    }

    function invalidProof(
        VMTypes.Request memory request,
        VMTypes.Message memory m,
        VMTypes.Evidence memory evidence,
        bytes memory proposalSig,
        bytes memory pcSig,
        bytes memory previousSig,
        VMTypes.Params calldata p
    ) external {
        Session storage s = sessions[m.sid];
        require(msg.sender == s.params.buyer, "buyer");
        (uint256 tau,) = authenticate(s, request, m, evidence, proposalSig, pcSig, previousSig, p, false);
        require(
            !checker.checkProofs(request, evidence, m.sid, tau, m.round, m.previousToken, p.vkRoot),
            "proofs valid"
        );
        close(m.sid, s, true);
    }

    function wrongData(
        VMTypes.Request memory request,
        VMTypes.Message memory m,
        VMTypes.Evidence memory evidence,
        VMTypes.Delivery memory data,
        bytes memory proposalSig,
        bytes memory confirmSig,
        bytes memory deliverySig,
        bytes memory pcSig,
        bytes memory previousSig,
        VMTypes.Params calldata p
    ) external {
        Session storage s = sessions[m.sid];
        require(msg.sender == s.params.buyer, "buyer");
        (uint256 tau, bytes32 proposalHash) = authenticate(s, request, m, evidence, proposalSig, pcSig, previousSig, p, false);
        signed(s.params.buyer, m.sid, m.round, 1, proposalHash, confirmSig);
        signed(s.params.owner, m.sid, m.round, 2, deliveryHash(proposalHash, data), deliverySig);
        require(
            checker.checkProofs(request, evidence, m.sid, tau, m.round, m.previousToken, p.vkRoot),
            "invalid proposal"
        );
        require(!checker.checkData(request, m, evidence, data), "data valid");
        close(m.sid, s, true);
    }

    function refusedPayment(
        VMTypes.Request memory request,
        VMTypes.Message memory m,
        VMTypes.Evidence memory evidence,
        VMTypes.Delivery memory data,
        bytes memory proposalSig,
        bytes memory confirmSig,
        bytes memory pcSig,
        bytes memory previousSig,
        VMTypes.Params calldata p
    ) external {
        Session storage s = sessions[m.sid];
        require(msg.sender == s.params.owner, "owner");
        (uint256 tau, bytes32 proposalHash) = authenticate(s, request, m, evidence, proposalSig, pcSig, previousSig, p, true);
        signed(s.params.buyer, m.sid, m.round, 1, proposalHash, confirmSig);
        require(
            checker.checkProofs(request, evidence, m.sid, tau, m.round, m.previousToken, p.vkRoot)
                && checker.checkData(request, m, evidence, data),
            "invalid round"
        );
        s.paid = uint16(m.round);
        close(m.sid, s, false);
    }

    function withdraw() external {
        uint256 amount = credits[msg.sender];
        require(amount > 0, "no credit");
        credits[msg.sender] = 0;
        (bool ok,) = msg.sender.call{value: amount}("");
        require(ok, "transfer");
    }
}
