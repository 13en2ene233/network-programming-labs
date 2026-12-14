// No DOM emulator needed: exercise the request ID generator with randomUUID absent.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const web = path.join(__dirname, '..', 'web');
for (const name of ['app.js', 'typewriter.js']) new vm.Script(fs.readFileSync(path.join(web, name), 'utf8'));
const source = fs.readFileSync(path.join(web, 'app.js'), 'utf8');
const generator = source.split('\n').find(line => line.startsWith('function requestUUID()'));
assert(generator);
const context = vm.createContext({crypto:{getRandomValues:require('node:crypto').webcrypto.getRandomValues.bind(require('node:crypto').webcrypto)}});
vm.runInContext(generator, context);
const ids = new Set();
for(let i=0;i<1000;i++) {
  const id=vm.runInContext('requestUUID()',context);
  assert.match(id,/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  ids.add(id);
}
assert.equal(ids.size,1000);
console.log('Frontend syntax and 1000 LAN-compatible UUIDs: PASS');
