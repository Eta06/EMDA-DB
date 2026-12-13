from pathlib import Path
source=Path("probe.rs").read_text()
source=source.replace('    let s = CheckpointStore::open_managed_with_delta_point_reads(&dir)?;', '''    let shared = args.next().unwrap() == "shared";
    let key = |i| {
        let mut k = key(i);
        if shared {
            k.copy_within(0..8,8);
            k[..8].copy_from_slice(b"tenantA/");
        }
        k
    };
    let s = CheckpointStore::open_managed_with_delta_point_reads(&dir)?;''', 1)
source=source.replace("if i % 5 == 0", "if !shared && i % 5 == 0").replace("(i%5 != 0)", "(shared || i%5 != 0)")
Path("examples/probe.rs").write_text(source)
