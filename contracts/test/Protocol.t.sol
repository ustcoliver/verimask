// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;
import "forge-std/Test.sol";
import "../src/SharedVC.sol";

contract ProtocolTest is Test {
    string fixture;
    SharedVC vc;
    DataContract dc;
    RoundVerifier checker;
    Groth16Verifier generic;
    PoseidonHasher hasher;
    address owner;
    address buyer;
    uint256 ownerKey;
    uint256 buyerKey;
    VMTypes.Request request;
    VMTypes.Request creationRequest;

    struct Bundle {
        VMTypes.Message m;
        VMTypes.Evidence e;
        VMTypes.Delivery d;
        bytes proposalSig;
        bytes confirmSig;
        bytes deliverySig;
        bytes pcSig;
        bytes previousSig;
        bytes paymentSig;
        uint256 token;
    }

    function bytesAt(string memory path) internal view returns (bytes memory) {
        return vm.parseJsonBytes(fixture, path);
    }

    function sessionPath(uint256 i) internal pure returns (string memory) {
        return string.concat(".sessions[", vm.toString(i), "]");
    }

    function rowPath(uint256 i, uint256 round) internal pure returns (string memory) {
        return string.concat(sessionPath(i), ".rounds[", vm.toString(round - 1), "]");
    }

    function paramsAt(uint256 i) internal view returns (VMTypes.Params memory) {
        return abi.decode(bytesAt(string.concat(sessionPath(i), ".params")), (VMTypes.Params));
    }

    function sidAt(uint256 i) internal view returns (uint256) {
        return vm.parseJsonUint(fixture, string.concat(sessionPath(i), ".sid"));
    }

    function expectedTau(VMTypes.Params memory p) internal view returns (uint256) {
        uint256 field = 21888242871839275222246405745257275088548364400416034343698204186575808495617;
        uint256[] memory words = new uint256[](3);
        words[0] = uint256(keccak256(abi.encode(block.chainid, address(vc), p))) % field;
        words[1] = p.rDO;
        words[2] = p.rDR;
        return Poseidon2.hash(0x564d0101, words);
    }

    function paramsFor(uint256 sid) internal view returns (VMTypes.Params memory) {
        return paramsAt(sid == sidAt(1) ? 1 : 0);
    }

    function bundle(uint256 i, uint256 round) internal view returns (Bundle memory b) {
        string memory path = rowPath(i, round);
        b.m = abi.decode(bytesAt(string.concat(path, ".message")), (VMTypes.Message));
        b.e = abi.decode(bytesAt(string.concat(path, ".evidence")), (VMTypes.Evidence));
        b.d = abi.decode(bytesAt(string.concat(path, ".data")), (VMTypes.Delivery));
        b.proposalSig = bytesAt(string.concat(path, ".proposalSig"));
        b.confirmSig = bytesAt(string.concat(path, ".confirmSig"));
        b.deliverySig = bytesAt(string.concat(path, ".deliverySig"));
        b.pcSig = bytesAt(string.concat(path, ".pcSig"));
        b.previousSig = bytesAt(string.concat(path, ".previousSig"));
        b.paymentSig = bytesAt(string.concat(path, ".paymentSig"));
        b.token = vm.parseJsonUint(fixture, string.concat(path, ".token"));
    }

    function sign(uint256 key, uint256 sid, uint256 round, uint256 kind, bytes32 hash) internal returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, vc.digest(sid, round, kind, hash));
        return abi.encodePacked(r, s, v);
    }

    function setUp() public {
        fixture = vm.readFile(vm.envString("VERIMASK_FIXTURE"));
        owner = vm.parseJsonAddress(fixture, ".owner");
        buyer = vm.parseJsonAddress(fixture, ".buyer");
        ownerKey = vm.parseJsonUint(fixture, ".ownerKey");
        buyerKey = vm.parseJsonUint(fixture, ".buyerKey");
        assertEq(vm.addr(ownerKey), owner);
        assertEq(vm.addr(buyerKey), buyer);
        vm.chainId(31337);
        vm.warp(100);
        vm.roll(10);
        vm.deal(owner, 10000);
        vm.deal(buyer, 10000);
        generic = new Groth16Verifier();
        if (keccak256(bytes(vm.parseJsonString(fixture,".payment_algorithm"))) == keccak256("sha256")) {
            hasher = new SHA256Hasher();
        } else { hasher = new PoseidonHasher(); }
        VMTypes.Evidence memory first = abi.decode(bytesAt(".sessions[0].rounds[0].evidence"),(VMTypes.Evidence));
        address paymentTarget = address(uint160(first.pc.key[0]));
        bytes memory runtime = vm.parseJsonBytes(fixture,".payment_runtime");
        vm.etch(paymentTarget,runtime);
        assertEq(uint256(paymentTarget.codehash),first.pc.key[1]);
        checker = new RoundVerifier(generic,hasher,paymentTarget,first.pc.id,keccak256(abi.encode(first.pc.key)));
        SharedVC deployed = new SharedVC(checker);
        vm.etch(address(0x1000), address(deployed).code);
        vc = SharedVC(address(0x1000));
        DataContract deployedDC = new DataContract(owner);
        vm.etch(address(0x2000), address(deployedDC).code);
        dc = DataContract(address(0x2000));
        request = abi.decode(bytesAt(".request"), (VMTypes.Request));
        creationRequest = abi.decode(bytesAt(".creation_request"), (VMTypes.Request));
        for (uint256 i; i < request.roots.length; i++) {
            vm.prank(owner);
            dc.register(i, 1, request.roots[i]);
        }
        vm.roll(11);
    }

    function create(uint256 i) internal returns (uint256 sid) {
        VMTypes.Params memory p = paramsAt(i);
        vm.prank(owner);
        sid = vc.create{value: p.deposit}(p, creationRequest.roots, 1, expectedTau(p));
        assertEq(sid, sidAt(i));
        (, uint256 tau, bytes32 theta) = vc.params(sid, p);
        assertEq(tau, vm.parseJsonUint(fixture, string.concat(sessionPath(i), ".tau")));
        assertEq(theta, vm.parseJsonBytes32(fixture, string.concat(sessionPath(i), ".theta")));
    }

    function activate(uint256 i) internal returns (uint256 sid) {
        sid = create(i);
        bytes32 theta = vc.sessionCommitment(sid);
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, theta);
    }

    function proofCheck(Bundle memory b) internal view returns (bool) {
        uint256 tau = expectedTau(paramsFor(b.m.sid));
        return checker.checkProofs(request, b.e, b.m.sid, tau, b.m.round, b.m.previousToken, paramsAt(0).vkRoot);
    }

    function pay(Bundle memory b) internal {
        vm.prank(owner);
        vc.recordPayment(b.m.sid, b.m.round, b.token, b.paymentSig);
    }

    function finish(uint256 sid) internal {
        vm.prank(owner);
        vc.startClose(sid);
        (,, uint256 end) = vc.state(sid);
        vm.warp(end + 1);
        vm.prank(buyer);
        vc.finishClose(sid);
    }

    function terminal(uint256 sid, uint256 paid, bool punish) internal {
        (SharedVC.Phase phase,, uint256 end) = vc.state(sid);
        if (phase == SharedVC.Phase.Closing) {
            vm.warp(end + 1);
            vm.prank(buyer);
            vc.finishClose(sid);
        }
        uint256 actual;
        (phase, actual,) = vc.state(sid);
        assertEq(uint256(phase), uint256(SharedVC.Phase.Closed));
        assertEq(actual, paid);
        assertEq(vc.credits(owner), paid * 100 + (punish ? 0 : 200));
        assertEq(vc.credits(buyer), (3 - paid) * 100 + (punish ? 200 : 0));
        assertEq(address(vc).balance, 500);
    }

    function callInvalid(Bundle memory b) internal {
        vm.prank(buyer);
        vc.invalidProof(request, b.m, b.e, b.proposalSig, b.pcSig, b.previousSig, paramsFor(b.m.sid));
    }

    function badProof(Bundle memory b, uint256 round, string memory kind) internal view returns (Bundle memory) {
        string memory path = string.concat(rowPath(0, round), ".variants.", kind);
        b.m = abi.decode(bytesAt(string.concat(path, ".message")), (VMTypes.Message));
        b.e = abi.decode(bytesAt(string.concat(path, ".evidence")), (VMTypes.Evidence));
        b.proposalSig = bytesAt(string.concat(path, ".proposalSig"));
        return b;
    }

    function badData(Bundle memory b, uint256 round, string memory kind) internal view returns (Bundle memory) {
        string memory path = string.concat(rowPath(0, round), ".variants.", kind);
        b.d = abi.decode(bytesAt(string.concat(path, ".data")), (VMTypes.Delivery));
        b.deliverySig = bytesAt(string.concat(path, ".deliverySig"));
        return b;
    }

    function callWrongData(Bundle memory b) internal {
        vm.prank(buyer);
        vc.wrongData(request, b.m, b.e, b.d, b.proposalSig, b.confirmSig, b.deliverySig, b.pcSig, b.previousSig, paramsFor(b.m.sid));
    }

    function callRefused(Bundle memory b) internal {
        vm.prank(owner);
        vc.refusedPayment(request, b.m, b.e, b.d, b.proposalSig, b.confirmSig, b.pcSig, b.previousSig, paramsFor(b.m.sid));
    }


    function testThreeRoundsAllObjectsAndSignatures() public {
        uint256 sid = activate(0);
        for (uint256 i = 1; i <= 3; i++) {
            Bundle memory b = bundle(0, i);
            assertTrue(proofCheck(b));
            assertTrue(checker.checkData(request, b.m, b.e, b.d));
            assertEq(vc.signer(sid, i, 0, vc.messageHash(b.m), b.proposalSig), owner);
            assertEq(vc.signer(sid, i, 1, vc.messageHash(b.m), b.confirmSig), buyer);
            assertEq(vc.signer(sid, i, 2, vc.deliveryHash(b.m, b.d), b.deliverySig), owner);
            assertEq(vc.signer(sid, i, 3, keccak256(abi.encode(b.e.pc)), b.pcSig), buyer);
            pay(b);
        }
        finish(sid);
        terminal(sid, 3, false);
        vm.prank(owner);
        vc.withdraw();
        assertEq(address(vc).balance, 0);
        vm.expectRevert();
        vm.prank(owner);
        vc.withdraw();
    }

    function testOnlyLastPaymentIsRecorded() public {
        uint256 sid = activate(0);
        pay(bundle(0, 3));
        vm.expectRevert();
        pay(bundle(0, 3));
        finish(sid);
        terminal(sid, 3, false);
        vm.prank(owner);
        vc.withdraw();
        assertEq(address(vc).balance, 0);
    }

    function testExtendedRoundCreationAndPaymentBounds() public {
        VMTypes.Params memory p = paramsAt(0);
        p.rounds = 1024;
        request.counts = new uint256[](1024);
        for (uint256 i; i < 1024; i++) request.counts[i] = 1;
        p.partitionHash = keccak256(abi.encode(request.counts));
        vm.prank(owner);
        vc.create{value: 200}(p, creationRequest.roots, 1, expectedTau(p));
        p.nonce++;
        p.rounds = 1025;
        vm.expectRevert();
        vm.prank(owner);
        vc.create{value: 200}(p, creationRequest.roots, 1, expectedTau(p));
        assertFalse(vc.validPayment(0, 0, 1025));
        uint256 anchor = 1;
        for (uint256 i; i < 1024; i++) anchor = hasher.payment(anchor);
        assertTrue(vc.validPayment(anchor, 1, 1024));
        assertFalse(vc.validPayment(anchor, 2, 1024));
    }

    function testZeroRounds() public {
        uint256 sid = activate(0);
        finish(sid);
        terminal(sid, 0, false);
    }

    function testCreateRequiresTheExactRegisteredSnapshotAndSchema() public {
        VMTypes.Params memory p = paramsAt(0);
        uint256 tau = expectedTau(p);
        vm.expectRevert();
        vm.prank(owner);
        vc.create{value: 200}(p, creationRequest.roots, 2, tau);

        creationRequest.roots[0] ^= 1;
        vm.expectRevert(bytes("schema snapshot differs"));
        vm.prank(owner);
        vc.create{value: 200}(p, creationRequest.roots, 1, tau);
    }

    function testStopAfterOneRound() public {
        uint256 sid = activate(0);
        pay(bundle(0, 1));
        finish(sid);
        terminal(sid, 1, false);
    }

    function testGenericVerifierAllKeysAndBadPublic() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        VMTypes.ProofCall[] memory calls = new VMTypes.ProofCall[](6);
        for (uint256 i; i < 4; i++) {
            calls[i] = b.e.ch[i];
        }
        calls[4] = b.e.ro[0];
        calls[5] = b.e.pc;
        for (uint256 i; i < 6; i++) {
            VMTypes.ProofCall memory p = calls[i];
            if (i == 5) {
                assertTrue(checker.checkPaymentProof(p,b.m.previousToken,paramsAt(0).vkRoot));
                p.inputs[0]++;
                assertFalse(checker.checkPaymentProof(p,b.m.previousToken,paramsAt(0).vkRoot));
            } else {
                assertTrue(generic.verifyBound(paramsAt(0).vkRoot, p.id, p.key, p.path, p.position, p.proof, p.inputs));
                p.inputs[0]++;
                assertFalse(generic.verify(p.key, p.proof, p.inputs));
            }
        }
    }

    function testDCUpdatesPreserveHistoricalSnapshot() public {
        uint256[] memory old = dc.snapshot(10);
        vm.prank(owner);
        dc.register(0, 1, 123456);
        vm.roll(12);
        assertEq(keccak256(abi.encode(dc.snapshot(10))), keccak256(abi.encode(old)));
        uint256[] memory nowRoots = dc.snapshot(11);
        assertEq(nowRoots.length, 3);
        assertEq(nowRoots[2], 123456);
        vm.expectRevert();
        dc.checkSnapshot(11, old);
    }

    function testDCUnauthorizedDuplicateAndFutureRoots() public {
        vm.expectRevert();
        dc.register(99, 1, 12);
        vm.expectRevert();
        vm.prank(owner);
        dc.register(99, 1, request.roots[0]);
        vm.expectRevert();
        dc.snapshot(11);
        uint256[] memory roots = request.roots;
        roots[0] = 123;
        vm.expectRevert();
        dc.checkSnapshot(10, roots);
    }

    function testDCReorderedRootsRejected() public {
        uint256[] memory roots = request.roots;
        (roots[0], roots[1]) = (roots[1], roots[0]);
        vm.expectRevert();
        dc.checkSnapshot(10, roots);
    }

    function testDCSchemaSelectionAndCanonicalZero() public {
        vm.prank(owner);
        dc.register(123, 2, 0);
        vm.roll(12);
        assertEq(dc.schemaSnapshot(11, 1).length, 3);
        assertEq(dc.schemaSnapshot(11, 2)[0], 0);
        vm.expectRevert();
        dc.checkSnapshot(11, 2, request.roots);
    }

    function testCombinedRequestAndEvidenceChecks() public view {
        Bundle memory b = bundle(0, 1);
        bytes32 header = paramsAt(0).requestHeaderHash;
        assertTrue(checker.matchesCreationRequest(creationRequest, header));
        assertFalse(checker.matchesCreationRequest(request, header));
        assertFalse(checker.matchesCreationRequest(creationRequest, bytes32(uint256(header) ^ 1)));
        assertTrue(checker.matchesEvidence(b.e, b.m.evidenceHash, b.m.commitmentsHash));
        assertFalse(checker.matchesEvidence(b.e, bytes32(uint256(b.m.evidenceHash) ^ 1), b.m.commitmentsHash));
        assertFalse(checker.matchesEvidence(b.e, b.m.evidenceHash, bytes32(uint256(b.m.commitmentsHash) ^ 1)));
    }

    function testConfirmationMismatchAndInsufficientFunds() public {
        uint256 sid = create(0);
        vm.expectRevert();
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, bytes32(0));
        bytes32 theta = vc.sessionCommitment(sid);
        vm.expectRevert();
        vm.prank(buyer);
        vc.confirm{value: 299}(sid, theta);
        vm.expectRevert();
        vc.confirm{value: 300}(sid, theta);
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, theta);
        vm.expectRevert();
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, theta);
    }

    function testNonceAndDepositRejected() public {
        VMTypes.Params memory p = paramsAt(0);
        vm.expectRevert();
        vm.prank(owner);
        vc.create{value: 199}(p, creationRequest.roots, 1, expectedTau(p));
        p.nonce = 2;
        vm.expectRevert();
        vm.prank(owner);
        vc.create{value: 200}(p, creationRequest.roots, 1, expectedTau(p));
    }

    function testTwoSessionsFundsAndReplayIsolation() public {
        uint256 a = activate(0);
        uint256 b = activate(1);
        assertEq(address(vc).balance, 1000);
        Bundle memory old = bundle(0, 1);
        old.m.sid = b;
        vm.expectRevert();
        callInvalid(old);
        pay(bundle(0, 1));
        finish(a);
        assertEq(vc.credits(owner), 300);
        assertEq(vc.credits(buyer), 200);
        vm.prank(owner);
        vc.withdraw();
        vm.prank(buyer);
        vc.withdraw();
        assertEq(address(vc).balance, 500);
        pay(bundle(1, 1));
        vm.prank(owner);
        vc.startClose(b);
        (,, uint256 end) = vc.state(b);
        vm.warp(end + 1);
        vm.prank(buyer);
        vc.finishClose(b);
        assertEq(vc.credits(owner), 300);
        assertEq(vc.credits(buyer), 200);
    }

    function testSignatureDomainRoleAndContent() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        bytes32 c = vc.messageHash(b.m);
        assertTrue(vc.signer(b.m.sid, 1, 1, c, b.proposalSig) != owner);
        assertTrue(vc.signer(b.m.sid, 2, 0, c, b.proposalSig) != owner);
        vm.chainId(31338);
        assertTrue(vc.signer(b.m.sid, 1, 0, c, b.proposalSig) != owner);
        vm.chainId(31337);
        b.m.dataHash++;
        vm.expectRevert();
        callInvalid(b);
    }

    function testInvalidCHSignedBySeller() public {
        uint256 sid = activate(0);
        Bundle memory b = badProof(bundle(0, 1), 1, "invalidCH");
        assertFalse(proofCheck(b));
        callInvalid(b);
        terminal(sid, 0, true);
        vm.expectRevert();
        callInvalid(b);
    }

    function testInvalidROSignedBySeller() public {
        uint256 sid = activate(0);
        Bundle memory b = badProof(bundle(0, 1), 1, "invalidRO");
        callInvalid(b);
        terminal(sid, 0, true);
    }

    function testValidProofCannotPunish() public {
        activate(0);
        vm.expectRevert();
        callInvalid(bundle(0, 1));
        (SharedVC.Phase p,,) = vc.state(sidAt(0));
        assertEq(uint256(p), uint256(SharedVC.Phase.Active));
    }

    function testBuyerDamagedProofCannotPunish() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        b.e.ch[0].proof[0] ^= 0x01;
        vm.expectRevert();
        callInvalid(b);
    }

    function testInvalidBuyerPCCannotPunish() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        b.e.pc.proof[0] ^= 0x01;
        b.m.evidenceHash = checker.evidenceHash(b.e);
        b.proposalSig = sign(ownerKey, b.m.sid, 1, 0, vc.messageHash(b.m));
        b.pcSig = sign(buyerKey, b.m.sid, 1, 3, keccak256(abi.encode(b.e.pc)));
        vm.expectRevert(bytes("buyer PC"));
        callInvalid(b);
    }

    function testDisputeWaitsForUnpostedPaymentReceipt() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongNumber"));
        assertEq(vc.credits(owner), 0);
        pay(bundle(0, 2));
        vm.expectRevert();
        callInvalid(badProof(bundle(0, 3), 3, "invalidCH"));
        terminal(sid, 2, true);
    }

    function testContractDomainAndCodeBinding() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        SharedVC other = new SharedVC(checker);
        assertTrue(other.signer(b.m.sid, 1, 0, vc.messageHash(b.m), b.proposalSig) != owner);
        assertEq(address(vc.checker()), address(checker));
        assertEq(address(checker.verifier()), address(generic));
        assertEq(address(checker.hasher()), address(hasher));
    }

    function testWrongKeyCannotPunishEvenSellerSigned() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        b.e.ch[0].key[0]++;
        b.m.evidenceHash = checker.evidenceHash(b.e);
        b.proposalSig = sign(ownerKey, b.m.sid, 1, 0, vc.messageHash(b.m));
        vm.expectRevert(bytes("key binding"));
        callInvalid(b);
    }

    function testWrongKeyMembershipRejected() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        b.e.ch[0].path[0] = bytes32(0);
        b.m.evidenceHash = checker.evidenceHash(b.e);
        b.proposalSig = sign(ownerKey, b.m.sid, 1, 0, vc.messageHash(b.m));
        vm.expectRevert(bytes("key binding"));
        callInvalid(b);
    }

    function testCHROCrossRecordCannotPass() public {
        uint256 sid = activate(0);
        Bundle memory b = bundle(0, 1);
        b.e.ro[0] = bundle(0, 2).e.ro[0];
        b.m.evidenceHash = checker.evidenceHash(b.e);
        b.proposalSig = sign(ownerKey, b.m.sid, 1, 0, vc.messageHash(b.m));
        assertFalse(proofCheck(b));
        callInvalid(b);
        terminal(sid, 0, true);
    }

    function testMissingCHSignedProposalRejected() public {
        uint256 sid = activate(0);
        Bundle memory b = bundle(0, 1);
        VMTypes.ProofCall[] memory short = new VMTypes.ProofCall[](3);
        for (uint256 i; i < 3; i++) {
            short[i] = b.e.ch[i];
        }
        b.e.ch = short;
        b.m.evidenceHash = checker.evidenceHash(b.e);
        b.m.commitmentsHash = checker.commitmentsHash(b.e);
        b.proposalSig = sign(ownerKey, b.m.sid, 1, 0, vc.messageHash(b.m));
        callInvalid(b);
        terminal(sid, 0, true);
    }

    function testWrongPlaintextSigned() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongNumber"));
        terminal(sid, 0, true);
    }

    function testWrongMaskedOutputSigned() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongMask"));
        terminal(sid, 0, true);
    }

    function testWrongOpeningSigned() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongOpening"));
        terminal(sid, 0, true);
    }

    function testBottomOpeningSigned() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongBottom"));
        terminal(sid, 0, true);
    }

    function testWrongObjectOrderSigned() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongOrder"));
        terminal(sid, 0, true);
    }

    function testBuyerForgedDeliveryCannotPunish() public {
        activate(0);
        Bundle memory bad = badData(bundle(0, 1), 1, "wrongNumber");
        bad.deliverySig = bundle(0, 1).deliverySig;
        vm.expectRevert();
        callWrongData(bad);
    }

    function testValidDeliveryCannotPunish() public {
        activate(0);
        vm.expectRevert();
        callWrongData(bundle(0, 1));
    }

    function testRefusedPaymentFirstRound() public {
        uint256 sid = activate(0);
        request.counts[1] = 2;
        vm.expectRevert(bytes("message contents"));
        callRefused(bundle(0, 1));
        request.counts[1] = 1;
        callRefused(bundle(0, 1));
        terminal(sid, 1, false);
        vm.expectRevert();
        pay(bundle(0, 1));
    }

    function testRefusedPaymentLastRoundAllObjects() public {
        uint256 sid = activate(0);
        pay(bundle(0, 1));
        pay(bundle(0, 2));
        Bundle memory b = bundle(0, 3);
        assertEq(b.e.ch.length, 4);
        callRefused(b);
        terminal(sid, 3, false);
    }

    function testRefusedPaymentNeedsBuyerSignature() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        b.confirmSig = b.proposalSig;
        vm.expectRevert();
        callRefused(b);
    }

    function testRefusedPaymentBadDataAndProofRejected() public {
        activate(0);
        vm.expectRevert();
        callRefused(badData(bundle(0, 1), 1, "wrongNumber"));
        vm.expectRevert();
        callRefused(badProof(bundle(0, 1), 1, "invalidCH"));
    }

    function testUnconfirmedCloseBoundaries() public {
        uint256 sid = create(0);
        vm.warp(110);
        vm.expectRevert();
        vm.prank(owner);
        vc.startClose(sid);
        vm.warp(111);
        vm.prank(owner);
        vc.startClose(sid);
        assertEq(vc.credits(owner), 200);
        vm.expectRevert();
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, bytes32(0));
        vm.expectRevert();
        vm.prank(owner);
        vc.startClose(sid);
    }

    function testBuyerCloseWaitsForLatestOffchainPayment() public {
        uint256 sid = activate(0);
        vm.warp(1000);
        vm.expectRevert();
        vm.prank(buyer);
        vc.startClose(sid);
        vm.warp(1001);
        vm.prank(buyer);
        vc.startClose(sid);
        (,, uint256 end) = vc.state(sid);
        vm.warp(end);
        pay(bundle(0, 1));
        vm.expectRevert();
        vm.prank(buyer);
        vc.finishClose(sid);
        vm.warp(end + 1);
        vm.prank(buyer);
        vc.finishClose(sid);
        terminal(sid, 1, false);
        vm.expectRevert();
        pay(bundle(0, 2));
    }

    function testRepeatedPaymentAndWrongPreimageRejected() public {
        activate(0);
        Bundle memory wrong = bundle(0, 1);
        wrong.token++;
        vm.expectRevert();
        pay(wrong);
        Bundle memory b = bundle(0, 1);
        pay(b);
        vm.expectRevert();
        pay(b);
    }

    function testCloseCannotReuseSessionOrChangeParameters() public {
        uint256 sid = activate(0);
        finish(sid);
        VMTypes.Params memory p = paramsAt(0);
        vm.expectRevert();
        vm.prank(owner);
        vc.create{value: 200}(p, creationRequest.roots, 1, expectedTau(p));
        vm.expectRevert();
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, bytes32(0));
    }

    function testUnderfundedValidProofMustRevert() public view {
        Bundle memory b = bundle(0, 1);
        VMTypes.ProofCall memory p = b.e.ro[0];
        bytes memory payload = abi.encodeCall(generic.verify, (p.key, p.proof, p.inputs));
        (bool funded, bytes memory result) = address(generic).staticcall{gas: 1000000}(payload);
        assertTrue(funded && abi.decode(result, (bool)));
        (bool underfunded,) = address(generic).staticcall{gas: 200000}(payload);
        assertFalse(underfunded, "underfunding must revert, not report an invalid proof");
    }

    function testGasBudgetCannotPunishValidSeller() public {
        uint256 sid = activate(0);
        Bundle memory b = bundle(0, 1);
        bytes memory payload = abi.encodeCall(
            vc.invalidProof, (request, b.m, b.e, b.proposalSig, b.pcSig, b.previousSig, paramsFor(b.m.sid))
        );
        uint256[4] memory budgets = [uint256(700000), 1000000, 1300000, 1700000];
        for (uint256 i; i < budgets.length; i++) {
            vm.prank(buyer);
            (bool accepted,) = address(vc).call{gas: budgets[i]}(payload);
            assertFalse(accepted, "a valid seller cannot be punished by selecting the gas budget");
            (SharedVC.Phase phase, uint256 paid,) = vc.state(sid);
            assertEq(uint256(phase), uint256(SharedVC.Phase.Active));
            assertEq(paid, 0);
            assertEq(vc.credits(owner), 0);
            assertEq(vc.credits(buyer), 0);
        }
    }

    function testRepeatedRORecordIsRejected() public view {
        Bundle memory b = bundle(0, 1);
        assertTrue(checker.uniqueRecords(request, b.e));
        VMTypes.ProofCall memory original = b.e.ro[0];
        b.e.ro = new VMTypes.ProofCall[](2);
        b.e.ro[0] = original;
        b.e.ro[1] = original;
        assertFalse(checker.uniqueRecords(request, b.e), "same endorsed record counted twice");
    }

    function testRecordIdentityUsesFieldNotAttribute() public view {
        Bundle memory b = bundle(0, 1);
        VMTypes.Request memory probe = request;
        VMTypes.ProofCall memory first;
        VMTypes.ProofCall memory second;
        first.inputs = new uint256[](5);
        second.inputs = new uint256[](5);
        // One shared dataset attribute, then different record-field digests.
        first.inputs[1] = 77;
        second.inputs[1] = 77;
        first.inputs[2] = 1;
        second.inputs[2] = 2;
        probe.metas = new uint256[](2);
        probe.metas[0] = uint256(2) << 108;
        probe.metas[1] = uint256(1) << 108;
        b.e.ro = new VMTypes.ProofCall[](2);
        b.e.ro[0] = first;
        b.e.ro[1] = second;
        // This tests identity selection only, not validity of synthetic proofs.
        assertTrue(checker.uniqueRecords(probe, b.e));
        probe.metas = new uint256[](1);
        probe.metas[0] = uint256(2) << 108;
        assertFalse(checker.uniqueRecords(probe, b.e), "attributes are not multiple records");
    }

    function testCommittedDisputeParamsRejectTamperingAndOtherSession() public {
        activate(0);
        activate(1);
        Bundle memory b = bundle(0, 1);
        VMTypes.Params memory p = paramsAt(0);
        p.vkRoot = bytes32(uint256(p.vkRoot) ^ 1);
        vm.expectRevert(bytes("session parameters"));
        vm.prank(buyer);
        vc.invalidProof(request, b.m, b.e, b.proposalSig, b.pcSig, b.previousSig, p);

        p = paramsAt(1);
        vm.expectRevert(bytes("session parameters"));
        vm.prank(buyer);
        vc.invalidProof(request, b.m, b.e, b.proposalSig, b.pcSig, b.previousSig, p);
    }

    function testOpenedDisputeRejectsTamperedPartition() public {
        activate(0);
        Bundle memory b = bundle(0, 1);
        request.counts[0] = 2;
        vm.expectRevert(bytes("message contents"));
        callInvalid(b);
        request.counts[0] = 1;
    }

    function testIncorrectProposedTauCannotActivateHonestBuyerAndDepositIsRecoverable() public {
        VMTypes.Params memory p = paramsAt(0);
        uint256 tau = expectedTau(p);
        vm.prank(owner);
        uint256 sid = vc.create{value: p.deposit}(p, creationRequest.roots, 1, tau ^ 1);
        vm.expectRevert(bytes("funds/configuration"));
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, keccak256(abi.encode(p, tau)));
        vm.expectRevert(bytes("session parameters"));
        vc.params(sid, p);
        vm.warp(p.confirmDeadline + 1);
        vm.prank(owner);
        vc.startClose(sid);
        assertEq(vc.credits(owner), p.deposit);
        vm.prank(owner);
        vc.withdraw();
        assertEq(address(vc).balance, 0);
    }

    function assertOpenedRequestRejected(VMTypes.Params memory p) internal {
        p.requestHeaderHash = checker.requestHeaderHash(request);
        uint256 tau = expectedTau(p);
        vm.prank(owner);
        uint256 sid = vc.create{value: p.deposit}(p, creationRequest.roots, 1, tau);
        vm.prank(buyer);
        vc.confirm{value: 300}(sid, keccak256(abi.encode(p, tau)));

        Bundle memory b = bundle(0, 1);
        b.m.sid = sid;
        vm.expectRevert(bytes("message contents"));
        vm.prank(buyer);
        vc.invalidProof(request, b.m, b.e, b.proposalSig, b.pcSig, b.previousSig, p);
    }

    function testDisputeRejectsWellCommittedRequestWithDifferentRoots() public {
        request.roots[0] ^= 1;
        assertOpenedRequestRejected(paramsAt(0));
    }

    function testDisputeRejectsWellCommittedRequestWithDifferentSchema() public {
        for (uint256 i; i < request.metas.length; ++i) request.metas[i] ^= uint256(1) << 117;
        assertOpenedRequestRejected(paramsAt(0));
    }

    function testDisputeRejectsWellCommittedMalformedRequest() public {
        request.arities[0] = 3;
        assertOpenedRequestRejected(paramsAt(0));
    }

    function testCrossRoundFrontRunRefusedPaymentCannotBlockInvalidProof() public {
        uint256 sid = activate(0);
        callRefused(bundle(0, 1));
        (SharedVC.Phase phase1, uint256 paid1, uint256 end1) = vc.state(sid);
        assertEq(uint256(phase1), uint256(SharedVC.Phase.Closing));
        assertEq(paid1, 1);

        vm.warp(block.timestamp + 10);
        callInvalid(badProof(bundle(0, 2), 2, "invalidCH"));
        (SharedVC.Phase phase2, uint256 paid2, uint256 end2) = vc.state(sid);
        assertEq(uint256(phase2), uint256(SharedVC.Phase.Closing));
        assertEq(paid2, 1);
        assertGt(end2, end1);

        vm.warp(block.timestamp + 5);
        vm.expectRevert(bytes("dispute decided"));
        callInvalid(badProof(bundle(0, 2), 2, "invalidCH"));
        vm.expectRevert(bytes("round context"));
        callRefused(bundle(0, 1));
        (,, uint256 end3) = vc.state(sid);
        assertEq(end3, end2);
        terminal(sid, 1, true);
    }

    function testSameRoundFrontRunRefusedPaymentCannotBlockWrongData() public {
        uint256 sid = activate(0);
        callRefused(bundle(0, 1));
        (, uint256 paid1,) = vc.state(sid);
        assertEq(paid1, 1);

        vm.warp(block.timestamp + 10);
        callWrongData(badData(bundle(0, 1), 1, "wrongNumber"));
        terminal(sid, 1, true);
    }

    function testReverseOrderWrongDataThenRefusedPaymentPreservesPunishment() public {
        uint256 sid = activate(0);
        callWrongData(badData(bundle(0, 1), 1, "wrongNumber"));
        (, uint256 paid0,) = vc.state(sid);
        assertEq(paid0, 0);

        vm.warp(block.timestamp + 10);
        callRefused(bundle(0, 1));
        terminal(sid, 1, true);
    }
}
