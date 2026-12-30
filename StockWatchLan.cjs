// Optional LAN beacon for a CD server. No listener and no device credentials.
const { createSocket } = require('node:dgram');
const { networkInterfaces } = require('node:os');
const { X509Certificate } = require('node:crypto');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

function announce() {
  const cert = new X509Certificate(readFileSync(join(__dirname,'var','robot-lan','server.crt')));
  if (Date.now() < Date.parse(cert.validFrom) || Date.now() >= Date.parse(cert.validTo)) return;
  for (const nic of Object.values(networkInterfaces()).flat()) {
    if (nic.internal || nic.family !== 'IPv4' || !cert.checkIP(nic.address)) continue;
    if (!/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(nic.address)) continue;
    const mask = nic.netmask.split('.').map(Number);
    const broadcast = nic.address.split('.').map((n,i)=>Number(n) | (255 ^ mask[i])).join('.');
    const sock = createSocket('udp4');
    sock.on('error', () => { try { sock.close(); } catch {} });
    sock.bind(0, nic.address, () => {
      sock.setBroadcast(true);
      sock.setTTL(1);
      sock.send('StockWatch/CD/1', 18794, broadcast, () => sock.close());
    });
  }
}
function tick() { try { announce(); } catch {} }
tick();
setInterval(tick, 4000);
