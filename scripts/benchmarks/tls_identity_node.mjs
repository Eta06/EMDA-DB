// The local Python pilot supplies temporary trust roots and credentials on stdin.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Client, ConnectError } from '../../sdk/node/index.js';

const { port, project, token, ca, wrongCa, label, expired, rotation, marker, chainCrls } = JSON.parse(readFileSync(0, 'utf8'));
const options = {
  host: '127.0.0.1', port, project, token, credential: 'operator',
  serverName: 'localhost', ca: readFileSync(ca), timeoutMs: 5000,
};
console.log(`Node ${process.version} / OpenSSL ${process.versions.openssl}`);
const chainErrors = {
  expired: 'CERT_HAS_EXPIRED',
  missing: 'UNABLE_TO_VERIFY_LEAF_SIGNATURE',
  signature: 'CERT_SIGNATURE_FAILURE',
  untrusted: 'UNABLE_TO_GET_ISSUER_CERT_LOCALLY',
};
const refusals = [];
if (rotation === 'chain-crls') {
  const pem = name => {
    const body = readFileSync(chainCrls[name]).toString('base64').match(/.{1,64}/g).join('\n');
    return `-----BEGIN X509 CRL-----\n${body}\n-----END X509 CRL-----\n`;
  };
  for (const [lists, expected] of [
    [['leaf', 'root'], null],
    [['revoked_leaf', 'root'], 'CERT_REVOKED'],
    [['leaf', 'revoked_ca'], 'CERT_REVOKED'],
    [['leaf', 'stale_ca'], 'CRL_HAS_EXPIRED'],
    [['stale_leaf', 'root'], 'CRL_HAS_EXPIRED'],
    [['leaf', 'damaged'], 'CRL_SIGNATURE_FAILURE'],
    [['leaf'], 'UNABLE_TO_GET_CRL'],
    [['root'], 'UNABLE_TO_GET_CRL'],
  ]) {
    const client = new Client({ ...options, serverCrl: lists.map(pem) });
    if (expected) {
      const refused = error => error instanceof ConnectError && error.cause?.code === expected;
      await assert.rejects(client.projectStatus(), refused);
      await assert.rejects(client.openSession(), refused);
    } else {
      assert.equal((await client.projectStatus()).storage, 'open');
      const session = await client.openSession();
      try {
        assert.equal((await session.projectStatus()).storage, 'open');
      } finally {
        session.close();
      }
    }
  }
  console.log(`PASSED ${label} Node SDK chain CRLs request and session`);
} else if (rotation && rotation !== 'read') {
  if (!Object.hasOwn(chainErrors, rotation)) throw new Error('Unknown case');
  refusals.push([rotation, {}, chainErrors[rotation]]);
} else if (expired) {
  refusals.push(['expired leaf', {}, 'CERT_HAS_EXPIRED']);
} else {
  const session = await new Client(options).openSession();
  try {
    if (rotation === 'read') {
      const value = await session.kvGet('marker');
      if (!value || value.toString('hex') !== marker) throw new Error('Unexpected marker');
      console.log(`PASSED ${label} Node SDK marker read`);
    } else {
      const status = await session.projectStatus();
      if (status.storage !== 'open') throw new Error('Unexpected storage status');
      console.log(`PASSED ${label} Node SDK authenticated project_status=open`);
      refusals.push(
        ['wrong root', { ca: readFileSync(wrongCa) }, 'UNABLE_TO_VERIFY_LEAF_SIGNATURE'],
        ['wrong name', { serverName: 'wrong-name.invalid' }, 'ERR_TLS_CERT_ALTNAME_INVALID'],
      );
    }
  } finally {
    session.close();
  }
}
for (const [name, override, expected] of refusals) {
  try {
    const unexpected = await new Client({ ...options, ...override }).openSession();
    unexpected.close();
    throw new Error(`Accepted ${name}`);
  } catch (error) {
    if (!(error instanceof ConnectError) || error.cause?.code !== expected) throw error;
    console.log(`REJECTED ${label} Node SDK ${name} (expected): ${expected}`);
  }
}
