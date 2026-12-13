//! Writes, checks or advances the mixed fixture with the revision it is built
//! in. See README.md. Paths in an economy selection are absolute, so keep DIR
//! at one location when a second revision opens it.
#[path = "../tests/fixtures/mixed-v09/workload.rs"]
mod workload;

fn main() {
    let mut args = std::env::args().skip(1);
    let action = args.next().expect("ACTION DIR");
    let root = std::fs::canonicalize(args.next().expect("ACTION DIR")).unwrap();
    match action.as_str() {
        "write" => workload::write(&root),
        "check" => workload::check(&root, false),
        "advance" => workload::advance(&root, false),
        "advance-reclaim" => workload::advance(&root, true),
        "check-advanced" => workload::check(&root, true),
        #[cfg(feature = "encrypted-backup")]
        "write-native" => {
            let store = native(&root);
            workload::fill_ordinary(&store);
        }
        #[cfg(feature = "encrypted-backup")]
        "check-native" => workload::check_ordinary(&native(&root), false),
        #[cfg(feature = "encrypted-backup")]
        "advance-native" => workload::advance_ordinary(&native(&root)),
        #[cfg(feature = "encrypted-backup")]
        "check-native-advanced" => workload::check_ordinary(&native(&root), true),
        _ => panic!("unknown action {action}"),
    }
}

#[cfg(feature = "encrypted-backup")]
fn native(root: &std::path::Path) -> database_engine::Store {
    let key = std::array::from_fn(|index| index as u8);
    database_engine::Store::open_encrypted_with_limits(
        root.join("native"),
        &key,
        Default::default(),
    )
    .unwrap()
}
