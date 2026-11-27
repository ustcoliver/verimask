//! Check the required link between ElGamal's plaintext point and symmetric key.
use ark_bn254::{Bn254, Fr};
use ark_crypto_primitives::snark::{CircuitSpecificSetupSNARK, SNARK};
use ark_ec::AffineRepr;
use ark_groth16::Groth16;
use ark_relations::r1cs::{ConstraintSynthesizer, ConstraintSystem};
use ark_std::rand::{rngs::StdRng, SeedableRng};
use zkrypto_circuits::{
    accepttrade::{self, circuit::AcceptTradeCircuit},
    gadget::{
        hashes::mimc7,
        symmetric_encrytions::{symmetric, SymmetricEncryption},
    },
};
fn main() {
    let mut rng = StdRng::seed_from_u64(2026110619);
    let rc = mimc7::Parameters {
        round_constants: mimc7::parameters::get_bn256_round_constants(),
    };
    type C = ark_ed_on_bn254::EdwardsProjective;
    type GG = ark_ed_on_bn254::constraints::EdwardsVar;
    type A = AcceptTradeCircuit<C, GG>;
    let height = std::env::args()
        .nth(2)
        .map(|x| x.parse().unwrap())
        .unwrap_or(33);
    let mut a =
        <A as accepttrade::MockingCircuit<C, GG>>::generate_circuit(rc.clone(), height, &mut rng)
            .unwrap();
    let correct_key = a.k_data.as_ref().unwrap().k;
    let delivered_point = a.CT_k_key.unwrap();
    let delivered_symmetric_key = *delivered_point.x().unwrap();
    a.CT_k_x.as_mut().unwrap().k += Fr::from(1u64);
    a.CT_k.as_mut().unwrap()[0] = symmetric::SymmetricEncryptionScheme::encrypt(
        rc.clone(),
        symmetric::Randomness { r: Fr::from(0u64) },
        a.CT_k_x.clone().unwrap(),
        symmetric::Plaintext { m: correct_key },
    )
    .unwrap()
    .c;
    let cs = ConstraintSystem::<Fr>::new_ref();
    a.clone().generate_constraints(cs.clone()).unwrap();
    let satisfied = cs.is_satisfied().unwrap();
    let result = symmetric::SymmetricEncryptionScheme::decrypt(
        rc,
        symmetric::SymmetricKey {
            k: delivered_symmetric_key,
        },
        symmetric::Ciphertext {
            r: Fr::from(0u64),
            c: a.CT_k.as_ref().unwrap()[0],
        },
    )
    .unwrap()
    .m;
    assert_ne!(result, correct_key);
    let mut image = vec![
        a.rt.unwrap(),
        a.nf.unwrap(),
        a.cmAzeroth.unwrap(),
        a.hk.unwrap(),
        a.addrseller.unwrap(),
    ];
    for p in [a.G_r.unwrap(), a.c1.unwrap()] {
        image.extend([*p.x().unwrap(), *p.y().unwrap()]);
    }
    image.extend(a.CT_k.clone().unwrap());
    let mut verified = false;
    if satisfied {
        let (pk, vk) = Groth16::<Bn254>::setup(a.clone(), &mut rng).unwrap();
        let proof = Groth16::<Bn254>::prove(&pk, a, &mut rng).unwrap();
        verified = Groth16::<Bn254>::verify(&vk, &image, &proof).unwrap();
    }
    let j = serde_json::json!({"wrong_delivery_r1cs_satisfied":satisfied,"proof_attempted":satisfied,"wrong_delivery_proof_verified":verified,"decrypts_to_registered_key":false,"constraints":cs.num_constraints(),"tree_height":height,"actual_tree_depth":height-1});
    println!("BINDING_CHECK {j}");
    if let Some(path) = std::env::args().nth(1) {
        std::fs::write(path, serde_json::to_vec_pretty(&j).unwrap()).unwrap();
    }
}
