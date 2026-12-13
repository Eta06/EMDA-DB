"""Insert two timed rustls provider calls into an isolated Linux export."""
from pathlib import Path

path = Path("src/bin/emda_server/main.rs")
text = path.read_text()
method = """
fn probe_random(where_: &str) {
    static ONCE: std::sync::Once = std::sync::Once::new();
    if std::env::var("EMDA_COST_PHASE").as_deref() != Ok(where_) {
        return;
    }
    ONCE.call_once(|| {
        let provider = tls_provider(true);
        let mut buf = [0_u8; 32];
        let start = Instant::now();
        provider.secure_random.fill(&mut buf).expect("first fill");
        let first = start.elapsed();
        let again = Instant::now();
        provider.secure_random.fill(&mut buf).expect("second fill");
        let second = again.elapsed();
        eprintln!("PROVIDER {} {} {}", where_, first.as_nanos(), second.as_nanos());
    });
}

"""
for needle, replacement in (
    ("fn tls_provider(", method + "fn tls_provider("),
    ("    notify_ready()?;", '    probe_random("ready");\n    notify_ready()?;'),
    ("        socket.set_nodelay(true)?;", '        socket.set_nodelay(true)?;\n        probe_random("handler");'),
):
    if text.count(needle) != 1:
        raise RuntimeError(needle)
    text = text.replace(needle, replacement)
path.write_text(text)
