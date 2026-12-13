import { syncBuiltinESMExports } from "node:module";
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import tls from 'node:tls';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';

const ack = Buffer.from('\x00\x00\x00\x19{"ok":true,"result":null}');
let last;
tls.createSecureContext = () => ({});
tls.connect = options => {
  const socket = new EventEmitter();
  socket.alpnProtocol = options.ALPNProtocols[0];
  socket.setNoDelay = socket.destroy = () => {};
  socket.write = frame => {
    last = frame;
    queueMicrotask(() => socket.emit('data', ack));
  };
  queueMicrotask(() => socket.emit('secureConnect'));
  return socket;
};
syncBuiltinESMExports();
const clients = {};
for (const [i, file] of process.argv.slice(2).entries()) {
  const { Client } = await import(pathToFileURL(file));
  clients['AB'[i]] = new Client({host:'127.0.0.1', port:7443, serverName:'localhost',
    project:'app', credential:'writer', token:'ab'.repeat(32), ca:'unused'});
}
for (const [prefix, count, bytes, reps] of [['k',1,64,7000],['k',16,64,6000],['k',16,4096,600],['ç/🐈',16,4096,300]]) {
  const entries = Array.from({length:count}, (_,i) => [prefix+i, Buffer.alloc(bytes,i)]);
  let reference;
  for (let cycle=0; cycle<5; ++cycle) {
    for (const arm of 'ABBA') {
      const session = await clients[arm].openSession();
      for (let i=0; i<50; ++i) await session.kvPutMany(entries);
      reference ??= Buffer.from(last);
      assert.deepEqual(last, reference);
      assert.equal(last.readUInt32BE(0), last.length-4);
      global.gc();
      const start = process.cpuUsage();
      const t = performance.now();
      for (let i=0; i<reps; ++i) await session.kvPutMany(entries);
      const us = (performance.now()-t)*1000/reps;
      const cpu = process.cpuUsage(start);
      assert.deepEqual(last, reference);
      session.close();
      console.log(JSON.stringify({prefix,count,bytes,cycle,arm,reps,us,cpu_us:(cpu.user+cpu.system)/reps,
        frame_bytes:last.length,sha256:createHash('sha256').update(last).digest('hex')}));
    }
  }
}
