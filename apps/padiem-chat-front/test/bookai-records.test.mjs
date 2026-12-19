import assert from 'node:assert/strict';
import test from 'node:test';
import {createFront} from '../worker.mjs';

const env={FRONT_ORIGIN:'https://host.invalid',FALLBACK_MODE:'service',COM2_CANONICAL:'off'};
const headers={'X-Bookai-Subject':'sub_fixture','X-Bookai-Timestamp':'1793534400',
  'X-Bookai-Signature':'a'.repeat(64),'content-type':'application/json'};
const sign=async request=>new Headers(request.headers);

for(const method of ['GET','POST']) {
  test(method+' preserves the signed path, subject and exact body',async()=>{
    const path='/api/bookai/records'+(method==='GET'?'?limit=1000&since=%31':'');
    const body=method==='POST'?'{"records":[]}':undefined;
    const handle=createFront({sign,fetchImpl:async request=>{
      assert.equal(request.url,'https://host.invalid'+path);
      assert.equal(request.method,method);
      for(const [name,value] of Object.entries(headers))assert.equal(request.headers.get(name),value);
      assert.equal(await request.text(),body||'');
      return Response.json(method==='GET'?{records:[],next_since:1,more:false}:{accepted:0,kept_newer:[]},
        {headers:{'cache-control':'private, no-store'}});
    }});
    const response=await handle(new Request('https://chat.padiem.net'+path,{method,headers,body}),env);
    assert.equal(response.status,200);
    assert.equal(response.headers.get('cache-control'),'private, no-store');
  });

  test(method+' on COM2 failure never reaches the old Cloudflare database',async()=>{
    let fallbackCalls=0;
    const handle=createFront({sign,fetchImpl:async()=>{throw Error('offline');}});
    const response=await handle(new Request('https://chat.padiem.net/api/bookai/records',
      {method,headers,body:method==='POST'?'{"records":[]}':undefined}),
      {...env,CHAT_WORKER:{fetch:async()=>{fallbackCalls++;return Response.json({records:[]});}}});
    assert.equal(response.status,502);
    assert.equal(fallbackCalls,0);
  });
}

// #9374: the BookAI key-login checks carry a persona key. They are forwarded byte for byte, and a refused
// COM2 connection answers 503 — the key is never handed to the old Cloudflare backup.
for(const path of ['/api/bookai/persona-key/login','/api/bookai/persona-key/check']) {
  test(path+' preserves the signed path, subject and exact body',{timeout:10000},async()=>{
    const body='{"key_id":"pkey_'+'0'.repeat(32)+'"}';
    const signed={...headers,'X-Bookai-Subject':'sub_bookai_persona_key_gate'};
    const handle=createFront({sign,fetchImpl:async request=>{
      assert.equal(request.url,'https://host.invalid'+path);
      assert.equal(request.method,'POST');
      for(const [name,value] of Object.entries(signed))assert.equal(request.headers.get(name),value);
      assert.equal(await request.text(),body);
      return Response.json({live:true},{headers:{'cache-control':'private, no-store'}});
    }});
    const response=await handle(new Request('https://chat.padiem.net'+path,{method:'POST',headers:signed,body}),env);
    assert.equal(response.status,200);
  });

  test(path+' on a refused COM2 connection never reaches the old Cloudflare backup',{timeout:10000},async()=>{
    let fallbackCalls=0;
    const handle=createFront({sign,fetchImpl:async()=>{throw Object.assign(new Error('connect ECONNREFUSED'),{code:'ECONNREFUSED'});}});
    const response=await handle(new Request('https://chat.padiem.net'+path,
      {method:'POST',headers,body:'{"key_id":"x"}'}),
      {...env,CHAT_WORKER:{fetch:async()=>{fallbackCalls++;return Response.json({ok:true});}}});
    assert.equal(response.status,503);
    assert.equal(fallbackCalls,0);
  });
}
