//! Fixtures using author trade circuits with the documented acceptance-key binding fix.
//! Registration/deposit are explicit reconstruction circuits, outside measured purchases.
use ark_bn254::{Bn254, Fr, G1Affine, G2Affine};
use ark_crypto_primitives::snark::{CircuitSpecificSetupSNARK, SNARK};
use ark_ec::{AffineRepr, CurveGroup, Group};
use ark_ff::{PrimeField, UniformRand, Zero};
use ark_groth16::{Groth16, Proof, VerifyingKey};
use ark_r1cs_std::{alloc::AllocVar, eq::EqGadget, fields::fp::FpVar, ToBitsGadget};
use ark_relations::r1cs::{
    ConstraintSynthesizer, ConstraintSystem, ConstraintSystemRef, SynthesisError,
};
use ark_std::rand::{rngs::StdRng, SeedableRng};
use std::{collections::BTreeMap, fs, path::Path, time::Instant};
use zkrypto_circuits::{
    accepttrade,
    gadget::{
        hashes::{mimc7, CRHScheme},
        merkle_tree::{mocking::MockingMerkleTree, Path as MPath},
        public_encryptions::{
            elgamal::{self, ElGamal},
            AsymmetricEncryptionScheme,
        },
        symmetric_encrytions::{symmetric, SymmetricEncryption},
    },
    generatetrade,
};
type C = ark_ed_on_bn254::EdwardsProjective;
type GG = ark_ed_on_bn254::constraints::EdwardsVar;
type G = generatetrade::circuit::generatetradeCircuit<C, GG>;
type A = accepttrade::circuit::AcceptTradeCircuit<C, GG>;
type Params = mimc7::Parameters<Fr>;
fn h(rc: &Params, x: &[Fr]) -> Fr {
    mimc7::MiMC::evaluate(rc, x).unwrap()
}
fn enc(rc: &Params, key: Fr, r: Fr, m: Fr) -> Fr {
    symmetric::SymmetricEncryptionScheme::encrypt(
        rc.clone(),
        symmetric::Randomness { r },
        symmetric::SymmetricKey { k: key },
        symmetric::Plaintext { m },
    )
    .unwrap()
    .c
}
fn dec(rc: &Params, key: Fr, r: Fr, c: Fr) -> Fr {
    symmetric::SymmetricEncryptionScheme::decrypt(
        rc.clone(),
        symmetric::SymmetricKey { k: key },
        symmetric::Ciphertext { r, c },
    )
    .unwrap()
    .m
}
fn ena(rc: &Params, key: Fr, r: Fr, balance: u64) -> Vec<Fr> {
    vec![
        r,
        enc(rc, key, r, Fr::zero()),
        enc(rc, key, r + Fr::from(1u64), Fr::zero()),
        enc(rc, key, r + Fr::from(2u64), Fr::from(balance)),
    ]
}
fn g1(p: G1Affine) -> Vec<String> {
    vec![p.x().unwrap().to_string(), p.y().unwrap().to_string()]
}
fn g2(p: G2Affine) -> Vec<String> {
    vec![
        p.x().unwrap().c1.to_string(),
        p.x().unwrap().c0.to_string(),
        p.y().unwrap().c1.to_string(),
        p.y().unwrap().c0.to_string(),
    ]
}
fn vk_args(v: &VerifyingKey<Bn254>) -> Vec<String> {
    let mut x = g1(v.alpha_g1);
    for p in [-v.beta_g2, -v.gamma_g2, -v.delta_g2] {
        x.extend(g2(p));
    }
    for p in &v.gamma_abc_g1 {
        x.extend(g1(*p));
    }
    x
}
fn proof_args(p: &Proof<Bn254>) -> Vec<String> {
    let mut x = g1(p.a);
    x.extend(g2(p.b));
    x.extend(g1(p.c));
    x
}
fn strings(xs: &[Fr]) -> Vec<String> {
    xs.iter().map(ToString::to_string).collect()
}
fn image_g(g: &G) -> Vec<Fr> {
    let mut x = vec![g.cm.unwrap()];
    x.extend(g.CT_ord.clone().unwrap());
    x.extend(g.ENA_before.clone().unwrap());
    x.extend(g.ENA_after.clone().unwrap());
    for p in [g.G_r.unwrap(), g.c1.unwrap()] {
        x.extend([*p.x().unwrap(), *p.y().unwrap()]);
    }
    x
}
fn image_a(a: &A) -> Vec<Fr> {
    let mut x = vec![
        a.rt.unwrap(),
        a.nf.unwrap(),
        a.cmAzeroth.unwrap(),
        a.hk.unwrap(),
        a.addrseller.unwrap(),
    ];
    for p in [a.G_r.unwrap(), a.c1.unwrap()] {
        x.extend([*p.x().unwrap(), *p.y().unwrap()]);
    }
    x.extend(a.CT_k.clone().unwrap());
    x
}
fn assert_circuit<T: ConstraintSynthesizer<Fr>>(c: T) -> usize {
    let cs = ConstraintSystem::<Fr>::new_ref();
    c.generate_constraints(cs.clone()).unwrap();
    assert!(cs.is_satisfied().unwrap());
    cs.num_constraints()
}
fn varhash(rc: &Params, x: &[FpVar<Fr>]) -> FpVar<Fr> {
    use zkrypto_circuits::gadget::hashes::constraints::CRHSchemeGadget;
    let p = mimc7::constraints::ParametersVar::new_constant(ConstraintSystemRef::None, rc).unwrap();
    mimc7::constraints::MiMCGadget::evaluate(&p, x).unwrap()
}
#[derive(Clone)]
struct Register {
    rc: Params,
    sk: Fr,
    key: Fr,
    data: Vec<Fr>,
    ct: Vec<Fr>,
    hk: Fr,
    ct_digest: Fr,
}
impl ConstraintSynthesizer<Fr> for Register {
    fn generate_constraints(self, cs: ConstraintSystemRef<Fr>) -> Result<(), SynthesisError> {
        let hk = FpVar::new_input(cs.clone(), || Ok(self.hk))?;
        let digest = FpVar::new_input(cs.clone(), || Ok(self.ct_digest))?;
        let sk = FpVar::new_witness(cs.clone(), || Ok(self.sk))?;
        let k = FpVar::new_witness(cs.clone(), || Ok(self.key))?;
        varhash(&self.rc, &[sk, k.clone()]).enforce_equal(&hk)?;
        let mut ciphertext = vec![];
        for (i, (m, c)) in self.data.iter().zip(&self.ct).enumerate() {
            let m = FpVar::new_witness(cs.clone(), || Ok(*m))?;
            let c = FpVar::new_witness(cs.clone(), || Ok(*c))?;
            let r = FpVar::Constant(Fr::from(i as u64));
            (&m + varhash(&self.rc, &[k.clone(), r])).enforce_equal(&c)?;
            ciphertext.push(c);
        }
        varhash(&self.rc, &ciphertext).enforce_equal(&digest)
    }
}
#[derive(Clone)]
struct Deposit {
    rc: Params,
    key: Fr,
    ena: Vec<Fr>,
    amount: u64,
    opening: Fr,
    note: Fr,
}
impl ConstraintSynthesizer<Fr> for Deposit {
    fn generate_constraints(self, cs: ConstraintSystemRef<Fr>) -> Result<(), SynthesisError> {
        let mut xs = vec![];
        for x in &self.ena {
            xs.push(FpVar::new_input(cs.clone(), || Ok(*x))?);
        }
        let amount = FpVar::new_input(cs.clone(), || Ok(Fr::from(self.amount)))?;
        let note = FpVar::new_input(cs.clone(), || Ok(self.note))?;
        let opening = FpVar::new_witness(cs.clone(), || Ok(self.opening))?;
        varhash(
            &self.rc,
            &[
                opening,
                FpVar::Constant(Fr::zero()),
                FpVar::Constant(Fr::zero()),
                FpVar::Constant(Fr::zero()),
                FpVar::Constant(Fr::from(2u64)),
            ],
        )
        .enforce_equal(&note)?;
        let bits = amount.to_bits_le()?;
        for b in &bits[64..] {
            b.enforce_equal(&ark_r1cs_std::boolean::Boolean::constant(false))?;
        }
        let key = FpVar::new_witness(cs.clone(), || Ok(self.key))?;
        for i in 0..3 {
            let r = &xs[0] + Fr::from(i as u64);
            let m = if i == 2 {
                amount.clone()
            } else {
                FpVar::Constant(Fr::zero())
            };
            (varhash(&self.rc, &[key.clone(), r]) + m).enforce_equal(&xs[i + 1])?;
        }
        Ok(())
    }
}
#[derive(Clone)]
struct Tree {
    nodes: Vec<BTreeMap<usize, Fr>>,
    zero: Vec<Fr>,
    count: usize,
    depth: usize,
}
impl Tree {
    fn new(depth: usize, rc: &Params) -> Self {
        let mut z = vec![Fr::zero()];
        for i in 0..depth {
            z.push(h(rc, &[z[i], z[i]]));
        }
        Self {
            nodes: (0..=depth).map(|_| BTreeMap::new()).collect(),
            zero: z,
            count: 0,
            depth,
        }
    }
    fn root(&self) -> Fr {
        *self.nodes[self.depth]
            .get(&0)
            .unwrap_or(&self.zero[self.depth])
    }
    fn insert(&mut self, rc: &Params, cm: Fr) -> MPath<accepttrade::circuit::FieldMTConfig<Fr>> {
        let at = self.count;
        self.count += 1;
        self.nodes[0].insert(at, h(rc, &[cm]));
        let mut idx = at;
        for level in 0..self.depth {
            let left = idx & !1;
            let a = *self.nodes[level].get(&left).unwrap_or(&self.zero[level]);
            let b = *self.nodes[level]
                .get(&(left + 1))
                .unwrap_or(&self.zero[level]);
            idx >>= 1;
            self.nodes[level + 1].insert(idx, h(rc, &[a, b]));
        }
        let sib = *self.nodes[0].get(&(at ^ 1)).unwrap_or(&self.zero[0]);
        let mut path = vec![];
        let mut idx = at;
        for level in 1..self.depth {
            idx >>= 1;
            path.push(
                *self.nodes[level]
                    .get(&(idx ^ 1))
                    .unwrap_or(&self.zero[level]),
            );
        }
        path.reverse();
        MPath {
            leaf_index: at,
            leaf_sibling_hash: sib,
            auth_path: path,
        }
    }
}
fn main() {
    let args = std::env::args().collect::<Vec<_>>();
    assert!(
        args.len() >= 2,
        "usage: fixtures OUT COUNT SEED | verify-deliveries CLIENT EVENTS"
    );
    if args[1] == "verify-deliveries" {
        let client: serde_json::Value =
            serde_json::from_slice(&fs::read(&args[2]).unwrap()).unwrap();
        let events: serde_json::Value =
            serde_json::from_slice(&fs::read(&args[3]).unwrap()).unwrap();
        let parse = |v: &serde_json::Value| v.as_str().unwrap().parse::<Fr>().unwrap();
        let rc = Params {
            round_constants: client["rc"].as_array().unwrap().iter().map(parse).collect(),
        };
        let sk = elgamal::SecretKey::<C>(client["buyer_secret"].as_str().unwrap().parse().unwrap());
        let params = elgamal::Parameters::<C> {
            generator: C::generator().into_affine(),
        };
        for event in events.as_array().unwrap() {
            let xs = event["inputs"].as_array().unwrap();
            let p = ark_ed_on_bn254::EdwardsAffine::new_unchecked(parse(&xs[5]), parse(&xs[6]));
            let q = ark_ed_on_bn254::EdwardsAffine::new_unchecked(parse(&xs[7]), parse(&xs[8]));
            assert!(
                p.is_on_curve()
                    && q.is_on_curve()
                    && p.is_in_correct_subgroup_assuming_on_curve()
                    && q.is_in_correct_subgroup_assuming_on_curve()
            );
            let point = ElGamal::<C>::decrypt(&params, &sk, &(p, q)).unwrap();
            let key = dec(&rc, *point.x().unwrap(), Fr::zero(), parse(&xs[9]));
            assert_eq!(key, parse(&client["data_key"]));
            for (i, c) in client["ciphertext"].as_array().unwrap().iter().enumerate() {
                assert_eq!(
                    dec(&rc, key, Fr::from(i as u64), parse(c)),
                    parse(&client["data"][i])
                );
            }
        }
        println!(
            "ONCHAIN_DELIVERIES_VERIFIED {}",
            events.as_array().unwrap().len()
        );
        return;
    }
    let out = Path::new(&args[1]);
    let count: usize = args.get(2).map(|x| x.parse().unwrap()).unwrap_or(1);
    let seed: u64 = args
        .get(3)
        .map(|x| x.parse().unwrap())
        .unwrap_or(2026110601);
    assert!((1..=100).contains(&count), "use 1..100 purchases");
    fs::create_dir(out).unwrap();
    let mut rng = StdRng::seed_from_u64(seed);
    let rc = Params {
        round_constants: mimc7::parameters::get_bn256_round_constants(),
    };
    let mut a =
        <A as accepttrade::MockingCircuit<C, GG>>::generate_circuit(rc.clone(), 33, &mut rng)
            .unwrap();
    let mut g = <G as generatetrade::MockingCircuit<C, GG>>::generate_circuit(rc.clone(), &mut rng)
        .unwrap();
    let params = elgamal::Parameters::<C> {
        generator: C::generator().into_affine(),
    };
    let (buyer_pk, buyer_sk) = ElGamal::<C>::keygen(&params, &mut rng).unwrap();
    let (seller_pk, seller_sk) = ElGamal::<C>::keygen(&params, &mut rng).unwrap();
    let account_key = Fr::rand(&mut rng);
    let initial = (count + 5) as u64;
    let mut current_ena = ena(&rc, account_key, Fr::rand(&mut rng), initial);
    let data = (0..30)
        .map(|i| Fr::from((i + 100) as u64))
        .collect::<Vec<_>>();
    let key = a.k_data.as_ref().unwrap().k;
    let ct = data
        .iter()
        .enumerate()
        .map(|(i, m)| enc(&rc, key, Fr::from(i as u64), *m))
        .collect::<Vec<_>>();
    let reg = Register {
        rc: rc.clone(),
        sk: a.skseller.unwrap(),
        key,
        data: data.clone(),
        ct: ct.clone(),
        hk: a.hk.unwrap(),
        ct_digest: h(&rc, &ct),
    };
    let opening = Fr::rand(&mut rng);
    let funding_note = h(
        &rc,
        &[opening, Fr::zero(), Fr::zero(), Fr::zero(), Fr::from(2u64)],
    );
    let deposit = Deposit {
        rc: rc.clone(),
        key: account_key,
        ena: current_ena.clone(),
        amount: initial,
        opening,
        note: funding_note,
    };
    let reg_count = assert_circuit(reg.clone());
    let dep_count = assert_circuit(deposit.clone());
    let (rpk, rvk) = Groth16::<Bn254>::setup(reg.clone(), &mut rng).unwrap();
    let (dpk, dvk) = Groth16::<Bn254>::setup(deposit.clone(), &mut rng).unwrap();
    let rp = Groth16::<Bn254>::prove(&rpk, reg.clone(), &mut rng).unwrap();
    let dp = Groth16::<Bn254>::prove(&dpk, deposit.clone(), &mut rng).unwrap();
    assert!(Groth16::<Bn254>::verify(&rvk, &[reg.hk, reg.ct_digest], &rp).unwrap());
    let mut di = current_ena.clone();
    di.push(Fr::from(initial));
    di.push(funding_note);
    assert!(Groth16::<Bn254>::verify(&dvk, &di, &dp).unwrap());
    let mut tree = Tree::new(32, &rc);
    let mut wallet_tree = Tree::new(32, &rc);
    wallet_tree.insert(&rc, funding_note);
    let initial_root = tree.root();
    let funded_root = wallet_tree.root();
    let mut pk_g = None;
    let mut pk_a = None;
    let mut rows = vec![];
    a.tk_addr = Some(Fr::zero());
    a.tk_id = Some(Fr::zero());
    a.pkbuyer = Some(buyer_pk);
    g.pk_cons = Some(buyer_pk);
    g.pk_peer = Some(seller_pk);
    g.h_k = a.hk;
    g.ENA_writer = a.addrseller;
    g.k_ENA = Some(symmetric::SymmetricKey { k: account_key });
    for index in 0..count {
        let nonce = Fr::rand(&mut rng);
        let fee = Fr::from(1u64);
        let cm = h(
            &rc,
            &[
                a.addrseller.unwrap(),
                nonce,
                fee,
                a.hk.unwrap(),
                *buyer_pk.x().unwrap(),
            ],
        );
        g.r = Some(nonce);
        g.fee = Some(fee);
        g.cm = Some(cm);
        g.ENA_before = Some(current_ena.clone());
        g.ENA_after = Some(ena(
            &rc,
            account_key,
            Fr::rand(&mut rng),
            initial - index as u64 - 1,
        ));
        let order_key = C::rand(&mut rng).into_affine();
        g.CT_ord_key = Some(order_key);
        g.CT_ord_key_x = Some(symmetric::SymmetricKey {
            k: *order_key.x().unwrap(),
        });
        g.CT_r = Some(elgamal::Randomness(ark_ed_on_bn254::Fr::rand(&mut rng)));
        let (ogr, oc1) =
            ElGamal::<C>::encrypt(&params, &seller_pk, &order_key, g.CT_r.as_ref().unwrap())
                .unwrap();
        g.G_r = Some(ogr);
        g.c1 = Some(oc1);
        let order = vec![
            *buyer_pk.x().unwrap(),
            *buyer_pk.y().unwrap(),
            nonce,
            fee,
            a.hk.unwrap(),
        ];
        g.CT_ord = Some(
            order
                .iter()
                .enumerate()
                .map(|(i, m)| enc(&rc, *order_key.x().unwrap(), Fr::from(i as u64), *m))
                .collect(),
        );
        let opened_order = ElGamal::<C>::decrypt(&params, &seller_sk, &(ogr, oc1)).unwrap();
        assert_eq!(opened_order, order_key);
        for (i, c) in g.CT_ord.as_ref().unwrap().iter().enumerate() {
            assert_eq!(
                dec(&rc, *opened_order.x().unwrap(), Fr::from(i as u64), *c),
                order[i]
            );
        }
        let path = tree.insert(&rc, cm);
        let root = tree.root();
        assert!(path.verify(&rc, &rc, &root, [cm]).unwrap());
        assert_eq!(path.get_test_root(&rc, &rc, [cm]).unwrap(), root);
        a.cm = Some(cm);
        a.r = Some(nonce);
        a.fee = Some(fee);
        a.nf = Some(h(&rc, &[a.skseller.unwrap(), cm]));
        a.rt = Some(root);
        a.leaf_pos = Some(index as u32);
        a.tree_proof = Some(path);
        a.oazeroth = Some(Fr::rand(&mut rng));
        a.cmAzeroth = Some(h(
            &rc,
            &[
                a.oazeroth.unwrap(),
                Fr::zero(),
                Fr::zero(),
                fee,
                a.addrseller.unwrap(),
            ],
        ));
        let msg = C::rand(&mut rng).into_affine();
        a.CT_k_key = Some(msg);
        a.CT_k_x = Some(symmetric::SymmetricKey {
            k: *msg.x().unwrap(),
        });
        a.CT_k_r = Some(elgamal::Randomness(ark_ed_on_bn254::Fr::rand(&mut rng)));
        let (agr, ac1) =
            ElGamal::<C>::encrypt(&params, &buyer_pk, &msg, a.CT_k_r.as_ref().unwrap()).unwrap();
        a.G_r = Some(agr);
        a.c1 = Some(ac1);
        a.CT_k = Some(vec![enc(&rc, *msg.x().unwrap(), Fr::zero(), key)]);
        let received_point = ElGamal::<C>::decrypt(&params, &buyer_sk, &(agr, ac1)).unwrap();
        let received_key = dec(
            &rc,
            *received_point.x().unwrap(),
            Fr::zero(),
            a.CT_k.as_ref().unwrap()[0],
        );
        assert_eq!(received_key, key);
        for (i, c) in ct.iter().enumerate() {
            assert_eq!(dec(&rc, received_key, Fr::from(i as u64), *c), data[i]);
        }
        let gc = assert_circuit(g.clone());
        let ac = assert_circuit(a.clone());
        if index == 0 {
            pk_g = Some(Groth16::<Bn254>::setup(g.clone(), &mut rng).unwrap());
            pk_a = Some(Groth16::<Bn254>::setup(a.clone(), &mut rng).unwrap());
        }
        let (gpk, gvk) = pk_g.as_ref().unwrap();
        let (apk, avk) = pk_a.as_ref().unwrap();
        let start = Instant::now();
        let gp = Groth16::<Bn254>::prove(gpk, g.clone(), &mut rng).unwrap();
        let ga = image_g(&g);
        let gt = start.elapsed().as_secs_f64();
        assert!(Groth16::<Bn254>::verify(gvk, &ga, &gp).unwrap());
        let start = Instant::now();
        let ap = Groth16::<Bn254>::prove(apk, a.clone(), &mut rng).unwrap();
        let aa = image_a(&a);
        let at = start.elapsed().as_secs_f64();
        assert!(Groth16::<Bn254>::verify(avk, &aa, &ap).unwrap());
        wallet_tree.insert(&rc, a.cmAzeroth.unwrap());
        let row = serde_json::json!({"index":index,"generate":{"inputs":strings(&ga),"proof":proof_args(&gp),"prove_s":gt,"constraints":gc},"accept":{"inputs":strings(&aa),"proof":proof_args(&ap),"prove_s":at,"constraints":ac},"claim":{"opening":a.oazeroth.unwrap().to_string(),"fee":"1","seller":a.addrseller.unwrap().to_string()},"root":root.to_string(),"note_root":wallet_tree.root().to_string(),"order_decryption_ok":true,"data_decryption_ok":true});
        rows.push(row);
        current_ena = g.ENA_after.clone().unwrap();
        println!("LINKED_ROUND {} OK", index);
    }
    let (_, gvk) = pk_g.as_ref().unwrap();
    let (_, avk) = pk_a.as_ref().unwrap();
    let original = env!("CARGO_PKG_NAME") == "zkmarket-adapted-fixtures";
    let result = serde_json::json!({"seed":seed,"count":count,"actual_tree_depth":32,"payload_bytes":960,"original_trade_circuits":original,"accept_delivery_binding_fix":!original,"registration":"reconstructed MiMC encryption+hash, not optimized MatPRG/CP","deposit":"reconstructed encryption consistency proof with a zero-valued change note","rc":strings(&rc.round_constants),"vk_generate":vk_args(gvk),"vk_accept":vk_args(avk),"vk_register":vk_args(&rvk),"vk_deposit":vk_args(&dvk),"initial_root":initial_root.to_string(),"funded_note_root":funded_root.to_string(),"initial_balance":initial,"seller_id":a.addrseller.unwrap().to_string(),"data":strings(&data),"ciphertext":strings(&ct),"data_key":key.to_string(),"register":{"inputs":strings(&[reg.hk,reg.ct_digest]),"proof":proof_args(&rp),"constraints":reg_count},"deposit":{"inputs":strings(&di),"proof":proof_args(&dp),"constraints":dep_count},"rounds":rows});
    fs::write(
        out.join("fixture.json"),
        serde_json::to_vec_pretty(&result).unwrap(),
    )
    .unwrap();
    let client = serde_json::json!({"rc":strings(&rc.round_constants),"buyer_secret":buyer_sk.0.to_string(),"data_key":key.to_string(),"data":strings(&data),"ciphertext":strings(&ct)});
    fs::write(
        out.join("client.json"),
        serde_json::to_vec_pretty(&client).unwrap(),
    )
    .unwrap();
}
