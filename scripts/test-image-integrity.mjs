import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const context={Uint8Array,DataView};vm.createContext(context);
vm.runInContext(fs.readFileSync(new URL('../public/image-integrity.js',import.meta.url),'utf8'),context);
const {validateBytes}=context.ALNUQTA_IMAGE_INTEGRITY;
// Known complete 1x1 PNG, then truncation and mid-stream corruption regressions.
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=','base64');
// Produce a fixture with valid chunk CRCs rather than relying on permissive decoders.
import zlib from 'node:zlib';
function crc(b){let n=0xffffffff;for(const v of b){n^=v;for(let i=0;i<8;i++)n=(n&1)?0xedb88320^(n>>>1):n>>>1;}return (n^0xffffffff)>>>0;}
function chunk(type,data){const b=Buffer.alloc(data.length+12);b.writeUInt32BE(data.length);b.write(type,4);data.copy(b,8);b.writeUInt32BE(crc(b.subarray(4,-4)),b.length-4);return b;}
const valid=Buffer.concat([png.subarray(0,8),chunk('IHDR',png.subarray(16,29)),chunk('IDAT',zlib.deflateSync(Buffer.from([0,0,255]))),chunk('IEND',Buffer.alloc(0))]);
assert.equal(validateBytes(valid,'image/png'),true);
assert.throws(()=>validateBytes(valid.subarray(0,-4),'image/png'));
const damaged=Buffer.from(valid);damaged[45]^=1;
assert.throws(()=>validateBytes(damaged,'image/png'));
const root=new URL('../assets/editorial/',import.meta.url);
for(const name of fs.readdirSync(root)){
 const type={png:'image/png',webp:'image/webp',jpg:'image/jpeg',jpeg:'image/jpeg'}[name.split('.').pop()];
 if(type)assert.equal(validateBytes(fs.readFileSync(new URL(name,root)),type),true,name);
}
assert(fs.readFileSync(new URL('../admin/dashboard.html',import.meta.url),'utf8').includes('await ALNUQTA_IMAGE_INTEGRITY.validateFile(file)'));
console.log('PASS: complete editorial images; truncated and corrupted PNGs rejected before upload');
