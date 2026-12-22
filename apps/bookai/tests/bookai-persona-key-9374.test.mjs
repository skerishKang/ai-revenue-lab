// #9374: AI 고객 키로 북AI 로그인 — Worker 쪽 계약. 컴2 는 가짜(서명 규칙은 실제와 같게 직접 계산해 확인한다).
import assert from 'node:assert/strict';
import {createBookAIAuth} from '../public/bookai-auth.mjs';
import {createHmac,createHash,randomBytes} from 'node:crypto';
// 끝나는 조건: 60초 안에 끝나지 않으면 실패로 끝낸다.
setTimeout(()=>{console.error('persona key test timed out');process.exit(1);},60000).unref();
const enc=new TextEncoder(), now=1761960000000, origin='https://bookai.padiem.net';
const b64=b=>Buffer.from(b).toString('base64url');
// 시험 값은 실행 때 만든다 — 파일에 비밀값처럼 보이는 글자를 두지 않는다.
const SECRET='synthetic-'+randomBytes(8).toString('hex');
const KEY='pak_'+randomBytes(32).toString('base64url');
const KEY_ID='pkey_'+randomBytes(16).toString('hex');
const SUBJECT='sub_persona_fixture', GATE='sub_bookai_persona_key_gate';
const auth=await crypto.subtle.generateKey({name:'ECDSA',namedCurve:'P-256'},true,['sign','verify']);
const client=await crypto.subtle.generateKey({name:'ECDSA',namedCurve:'P-256'},true,['sign','verify']);
const privateJwk=await crypto.subtle.exportKey('jwk',client.privateKey), pub=await crypto.subtle.exportKey('jwk',auth.publicKey);
pub.kid='test-auth';pub.alg='ES256';pub.use='sig';privateJwk.kid='b61-bookai-6affe050';
const header=b64(JSON.stringify({alg:'ES256',typ:'JWT',kid:'test-auth'}));
const payload=b64(JSON.stringify({iss:'https://auth.padiem.net',aud:'b61',token_use:'access',iat:now/1000,exp:now/1000+900,sub:'subject',account_id:'sub_central_fixture',sid:'session'}));
const centralToken=header+'.'+payload+'.'+b64(await crypto.subtle.sign({name:'ECDSA',hash:'SHA-256'},auth.privateKey,enc.encode(header+'.'+payload)));
const env={BOOKAI_AUTH_CLIENT_PRIVATE_JWK:JSON.stringify(privateJwk),BOOKAI_COM2_SYNC_SECRET:SECRET};

let live=true, loginStatus=null, checkStatus=null, calls=[];
const reset=()=>{calls=[];live=true;loginStatus=null;checkStatus=null;};
function signatureOk(url,init,path){ // 컴2 가 하는 확인을 그대로 다시 계산한다
 const h=init.headers, body=init.body;
 const canonical=['POST',path,h['X-Bookai-Timestamp'],h['X-Bookai-Subject'],createHash('sha256').update(body).digest('hex')].join('\n');
 return h['X-Bookai-Subject']===GATE&&createHmac('sha256',SECRET).update(canonical).digest('hex')===h['X-Bookai-Signature'];
}
const fetcher=async(url,init={})=>{
 calls.push({url,init});
 if(url.endsWith('/.well-known/jwks.json'))return Response.json({keys:[pub]});
 if(url.endsWith('/api/bookai/persona-key/login')){
  assert.ok(signatureOk(url,init,'/api/bookai/persona-key/login'),'login signature');
  if(loginStatus)return loginStatus==='throw'?Promise.reject(new Error('down')):Response.json({},{status:loginStatus});
  const body=JSON.parse(init.body);
  return body.key===KEY?Response.json({ok:true,subject:SUBJECT,key_id:KEY_ID,display_name:'시험 고객'}):Response.json({error:{code:'persona_key_invalid'}},{status:401});
 }
 if(url.endsWith('/api/bookai/persona-key/check')){
  assert.ok(signatureOk(url,init,'/api/bookai/persona-key/check'),'check signature');
  if(checkStatus)return checkStatus==='throw'?Promise.reject(new Error('down')):Response.json({},{status:checkStatus});
  return Response.json({live:live&&JSON.parse(init.body).key_id===KEY_ID});
 }
 if(url.includes('/api/bookai/records'))return Response.json({records:[],next_since:0,more:false});
 throw Error('unexpected upstream '+url);
};
const handler=createBookAIAuth({fetcher,clock:()=>now});
const post=(path,body,headers={})=>handler(new Request(origin+path,{method:'POST',headers:{origin,'content-type':'application/json',...headers},body:typeof body==='string'?body:JSON.stringify(body)}),env);
const get=(path,cookie)=>handler(new Request(origin+path,{headers:cookie?{cookie}:{}}),env);
const personaCalls=()=>calls.filter(c=>c.url.includes('/persona-key/'));
const cookieHeader=r=>r.headers.getSetCookie().map(v=>v.split(';')[0]).filter(v=>!/=$/.test(v)).join('; ');

// 1. 맞는 키 → 200 + 북AI 전용 세션 쿠키. 키 원본은 응답 어디에도 없다.
const login=await post('/api/auth/persona-key',{key:KEY},{'cf-connecting-ip':'203.0.113.9'});
assert.equal(login.status,200);
const loginText=await login.text();
const loginBody=JSON.parse(loginText);
assert.deepEqual(loginBody.account,{display_name:'시험 고객',ai_customer:true});
assert.equal(loginBody.ok,true);assert.match(loginBody.session_expires_at,/^2025-1[01]-\d\dT\d\d:\d\d:\d\dZ$/);
assert.ok(!loginText.includes(KEY)&&!JSON.stringify([...login.headers]).includes(KEY),'the key never comes back');
const sent=JSON.parse(personaCalls()[0].init.body);
assert.deepEqual(sent,{key:KEY,ip:'203.0.113.9'});
assert.equal(personaCalls()[0].url,'https://chat.padiem.net/api/bookai/persona-key/login');
const cookies=login.headers.getSetCookie();
const persona=cookies.find(v=>v.startsWith('__Host_bookai_persona=')&&!v.startsWith('__Host_bookai_persona=;'));
assert.ok(persona&&/HttpOnly/.test(persona)&&/Secure/.test(persona)&&/SameSite=Lax/.test(persona)&&/Max-Age=604800/.test(persona)&&/Path=\//.test(persona));
assert.ok(!persona.includes(KEY)&&!persona.includes(SECRET));
for(const name of ['session','refresh','state'])assert.ok(cookies.some(v=>v.startsWith('__Host_bookai_'+name+'=;')&&/Max-Age=0/.test(v)),'clears central '+name);
const session=cookieHeader(login);
assert.ok(session.startsWith('__Host_bookai_persona='));

// 2. 세션 확인: 키 세션만 persona_key_id 를 알려 준다. 기록은 일반 로그인과 같은 계정(sub_)으로 서명된다.
reset();
const who=await (await get('/auth/session',session)).json();
assert.deepEqual(who,{authenticated:true,account_id:SUBJECT,persona_key_id:KEY_ID});
assert.deepEqual(await (await get('/auth/session')).json(),{authenticated:false,account_id:null});
const api=await get('/api/bookai/records?since=0&limit=500',session);
assert.equal(api.status,200);
const records=calls.find(c=>c.url.includes('/api/bookai/records'));
const digest=createHash('sha256').update('').digest('hex');
assert.equal(records.init.headers['X-Bookai-Subject'],SUBJECT);
assert.equal(records.init.headers['X-Bookai-Signature'],createHmac('sha256',SECRET).update(['GET','/api/bookai/records?since=0&limit=500',now/1000,SUBJECT,digest].join('\n')).digest('hex'));
assert.ok(calls.findIndex(c=>c.url.endsWith('/persona-key/check'))<calls.indexOf(records),'liveness is checked before the records call');
assert.ok(!calls.some(c=>JSON.stringify(c).includes(KEY)),'the key is never sent again after login');

// 3. 키를 끊으면 그 키로 만든 세션도 바로 끊긴다(요청마다 다시 확인).
reset();live=false;
assert.deepEqual(await (await get('/auth/session',session)).json(),{authenticated:false,account_id:null});
assert.equal((await get('/api/bookai/records?since=0&limit=500',session)).status,401);
assert.ok(!calls.some(c=>c.url.includes('/api/bookai/records')),'no records call for a revoked key');
assert.equal((await post('/auth/refresh',{},{cookie:session})).status,401);
// 확인이 안 되면(컴2 5xx·429·네트워크 오류) 인증으로도 끊김으로도 보지 않고 503 auth_unavailable 로 닫는다.
for(const status of [500,502,503,429,'throw']){reset();checkStatus=status;
 const s=await get('/auth/session',session);assert.equal(s.status,503,status);assert.deepEqual(await s.json(),{error:'auth_unavailable'});
 const r=await get('/api/bookai/records?since=0&limit=500',session);assert.equal(r.status,503,status);assert.deepEqual(await r.json(),{error:'auth_unavailable'});
 const f=await post('/auth/refresh',{},{cookie:session});assert.equal(f.status,503,status);assert.deepEqual(await f.json(),{error:'auth_unavailable'});
 assert.ok(!calls.some(c=>c.url.includes('/api/bookai/records')),'no records call while the key check is unavailable');
}

// 4. 살아 있는 키 세션의 새로 고침은 그대로 통과한다.
reset();
const refreshed=await post('/auth/refresh',{},{cookie:session});
assert.equal(refreshed.status,200);assert.deepEqual(await refreshed.json(),{ok:true});

// 5. 실패는 이유를 구분하지 않는 같은 401, 반복 실패는 429, 컴2 장애는 503.
reset();
const wrong=await post('/api/auth/persona-key',{key:'pak_'+randomBytes(32).toString('base64url')});
assert.equal(wrong.status,401);assert.deepEqual(await wrong.json(),{error:{code:'persona_key_invalid'}});
assert.ok(!wrong.headers.getSetCookie().length);
reset();loginStatus=429;
const limited=await post('/api/auth/persona-key',{key:KEY});
assert.equal(limited.status,429);assert.deepEqual(await limited.json(),{error:{code:'persona_key_rate_limited'}});
for(const status of [500,503,'throw']){reset();loginStatus=status;
 const down=await post('/api/auth/persona-key',{key:KEY});assert.equal(down.status,503);assert.deepEqual(await down.json(),{error:{code:'auth_unavailable'}});assert.ok(!down.headers.getSetCookie().length);}
// 모양이 틀린 본문은 컴2 로 보내지 않고 같은 401.
for(const body of ['not json','[]','{}','{"key":1}','{"key":"x","extra":1}','{"key":"'+'a'.repeat(129)+'"}','x'.repeat(2000)]){
 reset();const bad=await post('/api/auth/persona-key',body);
 assert.equal(bad.status,401,body.slice(0,20));assert.deepEqual(await bad.json(),{error:{code:'persona_key_invalid'}});assert.equal(personaCalls().length,0);
}
reset();
assert.equal((await handler(new Request(origin+'/api/auth/persona-key',{method:'POST',headers:{origin,'content-type':'text/plain'},body:JSON.stringify({key:KEY})}),env)).status,401);
// 다른 출처·GET·비밀 없음 → 컴2 를 부르지 않는다.
assert.equal((await post('/api/auth/persona-key',{key:KEY},{origin:'https://evil.example'})).status,403);
assert.equal((await get('/api/auth/persona-key')).status,405);
assert.equal((await handler(new Request(origin+'/api/auth/persona-key',{method:'POST',headers:{origin,'content-type':'application/json'},body:JSON.stringify({key:KEY})}),{...env,BOOKAI_COM2_SYNC_SECRET:''})).status,503);
assert.equal(personaCalls().length,0);

// 6. 위조·변조·만료·다른 비밀로 만든 쿠키는 컴2 에 묻기 전에 거절한다.
reset();
const value=session.split('=')[1];
const [v,body,sig]=value.split('.');
const forged=b64(JSON.stringify({a:'sub_someone_else',k:KEY_ID,e:now/1000+999999}));
for(const bad of [v+'.'+forged+'.'+sig,v+'.'+body+'.'+sig.slice(0,-2)+'AA','v2.'+body+'.'+sig,'garbage',v+'.'+body]){
 assert.equal((await (await get('/auth/session','__Host_bookai_persona='+bad)).json()).authenticated,false);
}
assert.equal(personaCalls().length,0);
const later=createBookAIAuth({fetcher,clock:()=>now+8*24*3600*1000});
assert.equal((await (await later(new Request(origin+'/auth/session',{headers:{cookie:session}}),env)).json()).authenticated,false);
assert.equal(personaCalls().length,0);
const otherEnv={...env,BOOKAI_AUTH_CLIENT_PRIVATE_JWK:JSON.stringify({...privateJwk,d:'other'})};
assert.equal((await (await handler(new Request(origin+'/auth/session',{headers:{cookie:session}}),otherEnv)).json()).authenticated,false);
assert.equal(personaCalls().length,0);

// 7. 키 세션에서 막는 것: 탈퇴는 서버가 403. 그 밖에 일반 회원과 다른 제한은 없다.
reset();
const del=await post('/api/bookai/account/shared-delete',{confirm:true,account_id:SUBJECT},{cookie:session});
assert.equal(del.status,403);assert.equal((await del.json()).error.code,'persona_key_session_forbidden');
assert.ok(!calls.some(c=>c.url.includes('shared-delete')),'nothing reaches the deletion engine');
assert.equal((await post('/api/bookai/account/shared-delete',{confirm:true,account_id:SUBJECT})).status,401); // 키 세션이 아니면 예전 그대로
const syncPost=await post('/api/bookai/records',{records:[]},{cookie:session});
assert.equal(syncPost.status,200);

// 8. 로그아웃은 키 쿠키도 지운다(키 자체는 그대로 살아 있다).
reset();
const out=await post('/auth/logout',{},{cookie:session});
assert.equal(out.status,200);assert.ok(out.headers.getSetCookie().some(v=>v.startsWith('__Host_bookai_persona=;')&&/Max-Age=0/.test(v)));
assert.equal(live,true);

// 9. 공통 로그인 세션이 있으면 그것이 먼저다(키 쿠키는 영향 없음).
reset();
const both=await get('/auth/session','__Host_bookai_session='+centralToken+'; '+session);
assert.deepEqual(await both.json(),{authenticated:true,account_id:'sub_central_fixture'});
assert.equal(personaCalls().length,0);

console.log('PASS: persona key login — signed COM2 calls, key-only-once, per-request revocation, fail-closed, 401/429/503 mapping, forged cookies, delete 403, logout, central precedence');
