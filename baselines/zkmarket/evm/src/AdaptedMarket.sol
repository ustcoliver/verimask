// SPDX-License-Identifier: LGPL-3.0+
pragma solidity ^0.8.2;
import "./MiMC7.sol";

// Independent integration of the author's published 18/10-input circuits.
// Registration/deposit and note redemption are explicit reconstructed interfaces.
library DynamicGroth16 {
    uint256 constant R=21888242871839275222246405745257275088548364400416034343698204186575808495617;
    function mul(uint256 x,uint256 y,uint256 s) private view returns(uint256[2] memory p){
        uint256[3] memory a=[x,y,s];bool ok;
        assembly{ok:=staticcall(gas(),7,a,0x60,p,0x40)}require(ok,"mul");
    }
    function add(uint256[2] memory a,uint256[2] memory b) private view returns(uint256[2] memory p){
        uint256[4] memory v=[a[0],a[1],b[0],b[1]];bool ok;
        assembly{ok:=staticcall(gas(),6,v,0x80,p,0x40)}require(ok,"add");
    }
    function verify(uint256[] storage vk,uint256[] memory proof,uint256[] memory input) internal view returns(bool){
        require(proof.length==8 && vk.length==14+2*(input.length+1),"proof/key length");
        uint256[2] memory x=[vk[14],vk[15]];
        for(uint i=0;i<input.length;i++){require(input[i]<R,"field");x=add(x,mul(vk[16+2*i],vk[17+2*i],input[i]));}
        uint256[24] memory p;
        for(uint i=0;i<6;i++)p[i]=proof[i];
        p[6]=vk[0];p[7]=vk[1];for(uint i=0;i<4;i++)p[8+i]=vk[2+i];
        p[12]=x[0];p[13]=x[1];for(uint i=0;i<4;i++)p[14+i]=vk[6+i];
        p[18]=proof[6];p[19]=proof[7];for(uint i=0;i<4;i++)p[20+i]=vk[10+i];
        uint256[1] memory result;bool ok;
        assembly{ok:=staticcall(gas(),8,p,0x300,result,0x20)}require(ok,"pairing");return result[0]==1;
    }
}
contract AdaptedMarket {
    struct Tree{mapping(uint256=>uint256) filled;uint256 count;uint256 root;}
    uint256[] private genVK;uint256[] private accVK;uint256[] private regVK;uint256[] private depVK;
    uint256[32] public zeros;
    Tree private orders;Tree private notes;
    mapping(uint256=>bool) public orderRoots;
    mapping(uint256=>bool) public noteRoots;
    mapping(uint256=>bool) public pending;
    mapping(uint256=>bool) public nullifiers;
    mapping(uint256=>bool) public registered;
    mapping(uint256=>uint256) public ciphertextDigest;
    mapping(address=>uint256[4]) public balances;
    mapping(address=>bool) public funded;
    mapping(uint256=>bool) public noteExists;
    mapping(uint256=>bool) public redeemed;
    address payable public sellerEOA;uint256 public sellerID;
    event Order(uint256 commitment,uint256 position,uint256[9] ciphertext);
    event Delivered(uint256[10] inputs);
    event Registered(uint256 hk,uint256 ciphertextHash);
    constructor(uint256[] memory g,uint256[] memory a,uint256[] memory r,uint256[] memory d,address payable seller,uint256 sellerId){
        genVK=g;accVK=a;regVK=r;depVK=d;sellerEOA=seller;sellerID=sellerId;
        for(uint256 i=1;i<32;i++)zeros[i]=hash(zeros[i-1],zeros[i-1]);
        orders.root=hash(zeros[31],zeros[31]);notes.root=orders.root;
        orderRoots[orders.root]=true;noteRoots[notes.root]=true;
    }
    function hash(uint256 a,uint256 b) public pure returns(uint256){return uint256(MiMC7._hash(bytes32(a),bytes32(b)));}
    function insert(Tree storage tree,uint256 cm) private returns(uint256){
        uint256 pos=tree.count;require(pos<2**32,"tree full");uint256 value=hash(cm,cm);
        for(uint256 level=0;level<32;level++){
            if(pos%2==0){tree.filled[level]=value;value=hash(value,zeros[level]);}
            else value=hash(tree.filled[level],value);
            pos/=2;
        }
        tree.count++;tree.root=value;return value;
    }
    function registerData(uint256[] memory proof,uint256[] memory input) public {
        require(msg.sender==sellerEOA,"seller");require(input.length==2 && !registered[input[0]],"registration");
        require(DynamicGroth16.verify(regVK,proof,input),"invalid registration proof");
        registered[input[0]]=true;ciphertextDigest[input[0]]=input[1];emit Registered(input[0],input[1]);
    }
    function fund(uint256[] memory proof,uint256[] memory input) public payable {
        require(!funded[msg.sender] && input.length==6 && msg.value==input[4],"funding");
        require(DynamicGroth16.verify(depVK,proof,input),"invalid deposit proof");
        funded[msg.sender]=true;for(uint i=0;i<4;i++)balances[msg.sender][i]=input[i];
        // Azeroth-style funding also inserts a zero-valued change commitment.
        noteRoots[insert(notes,input[5])]=true;
    }
    function generateTrade(uint256[] memory proof,uint256[] memory input) public {
        require(input.length==18 && funded[msg.sender] && !pending[input[0]],"order");
        for(uint i=0;i<4;i++)require(balances[msg.sender][i]==input[6+i],"account");
        require(DynamicGroth16.verify(genVK,proof,input),"invalid generation proof");
        for(uint i=0;i<4;i++)balances[msg.sender][i]=input[10+i];
        pending[input[0]]=true;uint256 position=orders.count;orderRoots[insert(orders,input[0])]=true;
        uint256[9] memory ct;for(uint i=0;i<5;i++)ct[i]=input[1+i];for(uint i=0;i<4;i++)ct[5+i]=input[14+i];
        emit Order(input[0],position,ct);
    }
    function acceptTrade(uint256[] memory proof,uint256[] memory input) public {
        require(input.length==10 && orderRoots[input[0]] && !nullifiers[input[1]],"acceptance");
        require(registered[input[3]] && input[4]==sellerID,"registered data/seller");
        require(DynamicGroth16.verify(accVK,proof,input),"invalid acceptance proof");
        nullifiers[input[1]]=true;noteExists[input[2]]=true;noteRoots[insert(notes,input[2])]=true;
        uint256[10] memory values;for(uint i=0;i<10;i++)values[i]=input[i];emit Delivered(values);
    }
    // Revealing an opening redeems an anonymous fee commitment; separate from measured acceptance.
    function redeem(uint256 note,uint256 opening,uint256 fee) public {
        require(msg.sender==sellerEOA && noteExists[note] && !redeemed[note],"note");
        uint256 commitment=hash(hash(hash(hash(opening,0),0),fee),sellerID);
        require(commitment==note,"opening");redeemed[note]=true;
        (bool ok,)=sellerEOA.call{value:fee}("");require(ok,"transfer");
    }
    function roots() public view returns(uint256,uint256){return(orders.root,notes.root);}
}
