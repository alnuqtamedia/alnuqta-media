/* Validate complete image containers before uploading them to the newsroom. */
(() => {
  const table = Array.from({length:256}, (_,n) => {
    for (let i=0;i<8;i++) n=(n&1)?0xedb88320^(n>>>1):n>>>1;
    return n>>>0;
  });
  function validateBytes(bytes, type) {
    const b=bytes instanceof Uint8Array?bytes:new Uint8Array(bytes);
    const fail=()=>{throw new Error('ملف الصورة تالف أو غير مكتمل. أعد تصديره وارفع النسخة الأصلية.');};
    if(type==='image/png') {
      if(b.length<45 || [137,80,78,71,13,10,26,10].some((n,i)=>b[i]!==n)) fail();
      const view=new DataView(b.buffer,b.byteOffset,b.byteLength);
      let pos=8, data=false, ended=false, first=true;
      while(pos+12<=b.length) {
        const length=view.getUint32(pos), end=pos+12+length;
        if(end>b.length) fail();
        const kind=String.fromCharCode(...b.subarray(pos+4,pos+8));
        if(first && (kind!=='IHDR'||length!==13||!view.getUint32(pos+8)||!view.getUint32(pos+12))) fail();
        first=false;
        let crc=0xffffffff;
        for(let i=pos+4;i<pos+8+length;i++) crc=table[(crc^b[i])&255]^(crc>>>8);
        if(((crc^0xffffffff)>>>0)!==view.getUint32(pos+8+length)) fail();
        if(kind==='IDAT') data=true;
        pos=end;
        if(kind==='IEND'){if(length!==0||!data||pos!==b.length)fail();ended=true;break;}
      }
      if(!ended) fail();
    } else if(type==='image/webp') {
      const text=(a,z)=>String.fromCharCode(...b.subarray(a,z));
      if(b.length<20||text(0,4)!=='RIFF'||text(8,12)!=='WEBP'||new DataView(b.buffer,b.byteOffset,b.byteLength).getUint32(4,true)+8!==b.length)fail();
    } else if(type==='image/jpeg') {
      if(b.length<4||b[0]!==255||b[1]!==216||b[b.length-2]!==255||b[b.length-1]!==217)fail();
    } else if(type==='image/gif') {
      if(b.length<14||!/^GIF8[79]a$/.test(String.fromCharCode(...b.subarray(0,6)))||b[b.length-1]!==59)fail();
    }
    return true;
  }
  async function validateFile(file) {
    validateBytes(await file.arrayBuffer(),file.type);
    if(typeof createImageBitmap==='function') {
      const image=await createImageBitmap(file);
      try {if(!image.width||!image.height)throw new Error('الصورة فارغة.');}
      finally {image.close();}
    }
    return true;
  }
  globalThis.ALNUQTA_IMAGE_INTEGRITY={validateBytes,validateFile};
})();
