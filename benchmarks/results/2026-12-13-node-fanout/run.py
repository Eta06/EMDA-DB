"""Run at repository root with EMDA_SERVER set to the release build."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

root = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(root / "sdk/python"))
from test_conditional_kv import _ServerFixture, _cred

js = """
import assert from 'node:assert/strict';
import fs from 'node:fs';
const {url, sha, tokens, ...options} = JSON.parse(fs.readFileSync(0, 'utf8'));
const {Client, PartitionedProject} = await import(url);
const clients = Array.from({length:8}, (_, i) =>
  new Client({...options, token:tokens[i], project: 'bench' + i}));
const db = new PartitionedProject(clients);
const expected = [];
for (const [i, client] of clients.entries()) {
  await client.sql('CREATE TABLE items (id INT PRIMARY KEY, label TEXT)');
  await client.sql('INSERT INTO items VALUES (?, ?)', [i, 'İzmir' + i]);
  expected.push({columns:['id','label'], rows:[[i, 'İzmir' + i]]});
}
const query = async concurrency => {
  const start = performance.now();
  const result = await db.sqlReadAll('SELECT id, label FROM items WHERE id >= ?', [0], {concurrency});
  const ms = performance.now() - start;
  assert.deepEqual(result, expected);
  return ms;
};
for (const width of [1,4,4,1]) await query(width);
const trials = [];
for (let cycle = 0; cycle < 3; cycle++) {
  for (const width of [1,4,4,1]) {
    const samples = [];
    const before = process.cpuUsage();
    for (let n = 0; n < 20; n++) samples.push(await query(width));
    const cpu = process.cpuUsage(before);
    trials.push({width, client_cpu_us:cpu.user + cpu.system, ms:samples});
  }
}
console.log(JSON.stringify({sha, node:process.version, trials}, null, 2));
"""

with _ServerFixture() as server:
    config = json.loads(server.config_path.read_text())
    tokens = [secrets.token_hex(32) for _ in range(8)]
    config["projects"] = [
        dict(config["projects"][0], id=f"bench{i}", credentials=[_cred("admin", "admin", token)])
        for i, token in enumerate(tokens)
    ]
    server.config_path.write_text(json.dumps(config))
    if server.restart() != 0:
        raise RuntimeError("setup shutdown failed")
    subprocess.run(["node", "--input-type=module", "-e", js], check=True, text=True,
                   input=json.dumps(dict(url=(root / "sdk/node/index.js").as_uri(),
                                         sha=hashlib.sha256(Path(os.environ["EMDA_SERVER"]).read_bytes()).hexdigest(),
                                         host="127.0.0.1", serverName="localhost", port=server.port,
                                         ca=server.cert.read_text(), credential="admin",
                                         tokens=tokens)))
