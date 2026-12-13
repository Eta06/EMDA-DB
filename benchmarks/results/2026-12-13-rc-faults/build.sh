cargo test --locked --no-run --test enospc_tmpfs --message-format=json > enospc.jsonl
cargo test --locked --lib -- store::commit_process_tests store::group_commit_process_tests
cargo test --locked --no-fail-fast --test rc_durability --test metadata_witness --test commit_crash_matrix --test kernel_file_limit --test kernel_file_limit_copy --test checkpoint_delta_enospc
