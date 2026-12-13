from pathlib import Path

path = Path("examples/economy_index_bench.rs")
source = path.read_text()
start = source.index("fn key(n: usize)")
end = source.index("fn versioned_value(", start)
path.write_text(source[:start] + '''fn key(n: usize) -> [u8; 16] {
    let mut k = [b'0'; 16];
    k[0] = b'K';
    k[1..].copy_from_slice(format!("{n:015}").as_bytes());
    k
}

fn base_value(n: usize) -> Vec<u8> {
    let mut value = vec![(n % 251) as u8; VALUE_BYTES];
    value[..8].copy_from_slice(&(n as u64).to_be_bytes());
    value
}

''' + source[end:])
