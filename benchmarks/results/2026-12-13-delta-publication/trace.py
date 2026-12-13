from pathlib import Path
p=Path("src/checkpoint_store/delta_store.rs")
s=p.read_text()
start=s.index("    pub(super) fn publish_delta_inner(")
stop=s.index("    fn publish_manifest(",start)
a=s[start:stop]
for anchor,stage in [
("let mut references",None),
("let replayed = replay_changes","pre"),
("let header = RunHeader","replay"),
("let written = delta_blocks::write_new",None),
("let staged: io::Result<BlockRun>", "write"),
("let run = BlockRun::open", "dir"),
("check(&run)?;", "open"),
("Ok(run)\n","compare"),
("self.publish_manifest(",None),
("Arc::make_mut(", "manifest")]:
    assert a.count(anchor)==1,anchor
    code='let timer = std::time::Instant::now();' if not stage else 'eprint!("'+stage+'={} ", timer.elapsed().as_micros()); let timer = std::time::Instant::now();'
    a=a.replace(anchor,code+'\n        '+anchor,1)
p.write_text(s[:start]+a+s[stop:])
