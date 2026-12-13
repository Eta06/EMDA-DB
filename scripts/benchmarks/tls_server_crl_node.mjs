// Run from tls_identity_pilot.py with ephemeral loopback credentials on stdin.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Client, ConnectError } from '../../sdk/node/index.js';

const { port, project, token, ca, directory, label, leaf } = JSON.parse(readFileSync(0, 'utf8'));
const options = {
  host: '127.0.0.1', port, project, token, credential: 'operator',
  serverName: 'localhost', ca: readFileSync(ca), timeoutMs: 5000,
};
for (const [name, expected] of [
  ['other/current', 'UNABLE_TO_GET_CRL'],
  ['before', null],
  ['current', leaf === 'revoked' ? 'CERT_REVOKED' : null],
  ['stale', 'CRL_HAS_EXPIRED'],
  ['damaged', 'CRL_SIGNATURE_FAILURE'],
]) {
  const pem = readFileSync(join(directory, name + '.crl'));
  const serverCrl = name === 'current'
    ? [readFileSync(join(directory, 'other', 'current.crl')), pem]
    : pem.toString('ascii');
  const client = new Client({ ...options, serverCrl });
  for (const session of [false, true]) {
    if (expected) {
      await assert.rejects(session ? client.openSession() : client.projectStatus(),
        error => error instanceof ConnectError && error.cause?.code === expected);
    } else {
      const peer = session ? await client.openSession() : client;
      try {
        assert.equal((await peer.projectStatus()).storage, 'open');
      } finally {
        if (session) peer.close();
      }
    }
  }
  console.log(`PASSED ${label} Node ${leaf} ${name} CRL request and session: ${expected ?? 'open'}`);
}
