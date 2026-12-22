// 키 확인이 잠깐 안 될 때(네트워크 오류·5xx·429·읽을 수 없는 답)를 '끊긴 키'와 가른다.
// 컴2 는 가짜다(서명 규칙만 실제와 같게 계산해 확인한다). 시험 값은 실행 때 만든다.
import assert from 'node:assert/strict';
import test from 'node:test';
import {createBookAIAuth} from '../public/bookai-auth.mjs';
import {createHmac, createHash, randomBytes} from 'node:crypto';
setTimeout(()=>{console.error('persona check unavailable test timed out');process.exit(1);},60000).unref();
const enc=new TextEncoder(), now=1761960000000, origin='https://bookai.padiem.net';
const b64=b=>Buffer.from(b).toString('base64url');
const SECRET='synthetic-'+randomBytes(12).toString('hex');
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

/* checkMode: 'live' | 'revoked' | 500 | 502 | 503 | 429 | 'throw' | 'garbage' | 'empty' */
let checkMode='live', calls=[];
const reset=(mode='live')=>{calls=[];checkMode=mode;};
function signatureOk(init,path){
 const h=init.headers, body=init.body;
 const canonical=['POST',path,h['X-Bookai-Timestamp'],h['X-Bookai-Subject'],createHash('sha256').update(body).digest('hex')].join('\n');
 return h['X-Bookai-Subject']===GATE&&createHmac('sha256',SECRET).update(canonical).digest('hex')===h['X-Bookai-Signature'];
}
const fetcher=async(url,init={})=>{
 calls.push({url,init});
 if(url.endsWith('/.well-known/jwks.json'))return Response.json({keys:[pub]});
 if(url.endsWith('/api/bookai/persona-key/login')){
  assert.ok(signatureOk(init,'/api/bookai/persona-key/login'),'login signature');
  return Response.json({ok:true,subject:SUBJECT,key_id:KEY_ID,display_name:'시험 고객'});
 }
 if(url.endsWith('/api/bookai/persona-key/check')){
  assert.ok(signatureOk(init,'/api/bookai/persona-key/check'),'check signature');
  if(checkMode==='live')return Response.json({live:true});
  if(checkMode==='revoked')return Response.json({live:false});
  if(checkMode==='throw')return Promise.reject(new Error('network down'));
  if(checkMode==='garbage')return new Response('<html>gateway</html>',{status:200,headers:{'content-type':'text/html'}});
  if(checkMode==='empty')return Response.json({});
  return Response.json({error:{code:'auth_storage_error'}},{status:checkMode});
 }
 if(url.includes('/api/bookai/records'))return Response.json({records:[],next_since:0,more:false});
 throw Error('unexpected upstream '+url);
};
const handler=createBookAIAuth({fetcher,clock:()=>now});
const post=(path,body,headers={})=>handler(new Request(origin+path,{method:'POST',headers:{origin,'content-type':'application/json',...headers},body:typeof body==='string'?body:JSON.stringify(body)}),env);
const get=(path,cookie)=>handler(new Request(origin+path,{headers:cookie?{cookie}:{}}),env);
const cookieHeader=r=>r.headers.getSetCookie().map(v=>v.split(';')[0]).filter(v=>!/=$/.test(v)).join('; ');

reset();
const login=await post('/api/auth/persona-key',{key:KEY},{'cf-connecting-ip':'203.0.113.9'});
assert.equal(login.status,200);
const session=cookieHeader(login);
assert.ok(session.startsWith('__Host_bookai_persona='));
const UNAVAILABLE_MODES=[500,502,503,429,'throw','garbage','empty'];

test('살아 있는 키(200 live)는 지금처럼 통과한다',async()=>{
 reset('live');
 const who=await get('/auth/session',session);
 assert.equal(who.status,200);
 assert.deepEqual(await who.json(),{authenticated:true,account_id:SUBJECT,persona_key_id:KEY_ID});
 assert.equal((await get('/api/bookai/records?since=0&limit=500',session)).status,200);
 assert.deepEqual(await (await post('/auth/refresh',{},{cookie:session})).json(),{ok:true});
});

test('끊긴 키(live:false)는 지금처럼 인증 안 됨이다 — 401 과 authenticated:false',async()=>{
 reset('revoked');
 const who=await get('/auth/session',session);
 assert.equal(who.status,200);
 assert.deepEqual(await who.json(),{authenticated:false,account_id:null});
 const records=await get('/api/bookai/records?since=0&limit=500',session);
 assert.equal(records.status,401);
 assert.deepEqual(await records.json(),{error:'not_authenticated'});
 const refresh=await post('/auth/refresh',{},{cookie:session});
 assert.equal(refresh.status,401);
 assert.deepEqual(await refresh.json(),{error:'not_authenticated'});
 assert.ok(!calls.some(c=>c.url.includes('/api/bookai/records')));
});

test('확인 불가(네트워크 오류·5xx·429·읽을 수 없는 답)는 503 auth_unavailable 로 닫는다',async()=>{
 for(const mode of UNAVAILABLE_MODES){
  reset(mode);
  const who=await get('/auth/session',session);
  assert.equal(who.status,503,String(mode));
  assert.deepEqual(await who.json(),{error:'auth_unavailable'},String(mode));
  const records=await get('/api/bookai/records?since=0&limit=500',session);
  assert.equal(records.status,503,String(mode));
  assert.deepEqual(await records.json(),{error:'auth_unavailable'},String(mode));
  const refresh=await post('/auth/refresh',{},{cookie:session});
  assert.equal(refresh.status,503,String(mode));
  assert.deepEqual(await refresh.json(),{error:'auth_unavailable'},String(mode));
  assert.ok(!calls.some(c=>c.url.includes('/api/bookai/records')),'no records call while the check is unavailable');
  assert.ok(!calls.some(c=>c.url.includes('shared-delete')));
 }
});

test('모양이 틀린 쿠키는 컴2 를 부르지 않고 인증 안 됨이다(확인 불가가 아니다)',async()=>{
 reset('live');
 const bad=await get('/auth/session','__Host_bookai_persona=not-a-real-token');
 assert.equal(bad.status,200);
 assert.deepEqual(await bad.json(),{authenticated:false,account_id:null});
 assert.equal(calls.filter(c=>c.url.includes('/persona-key/check')).length,0);
});

test('확인 불가이어도 로그아웃은 쿠키를 지우고 200 이다',async()=>{
 for(const mode of ['throw',500]){
  reset(mode);
  const out=await post('/auth/logout',{},{cookie:session});
  assert.equal(out.status,200,String(mode));
  assert.deepEqual(await out.json(),{ok:true});
  const cleared=out.headers.getSetCookie();
  for(const name of ['session','refresh','persona'])assert.ok(cleared.some(v=>v.startsWith('__Host_bookai_'+name+'=;')&&/Max-Age=0/.test(v)),'clears '+name+' '+mode);
  assert.ok(!calls.some(c=>c.url.includes('/api/bookai/persona-key/check')),'logout does not wait for the key check');
 }
});

test('일반 구글 로그인 세션이 있으면 키 확인을 기다리지 않고 그대로 통과한다',async()=>{
 reset('throw');
 const both=await get('/auth/session','__Host_bookai_session='+centralToken+'; '+session);
 assert.equal(both.status,200);
 assert.deepEqual(await both.json(),{authenticated:true,account_id:'sub_central_fixture'});
 assert.equal(calls.filter(c=>c.url.includes('/persona-key/check')).length,0);
 const records=await get('/api/bookai/records?since=0&limit=500','__Host_bookai_session='+centralToken+'; '+session);
 assert.equal(records.status,200);
 assert.ok(!calls.some(c=>c.url.includes('/persona-key/check')));
});

test('확인 비밀이 없는 배포는 키 세션을 확인 불가로 닫는다',async()=>{
 reset('live');
 const who=await handler(new Request(origin+'/auth/session',{headers:{cookie:session}}),{...env,BOOKAI_COM2_SYNC_SECRET:''});
 assert.equal(who.status,503);
 assert.deepEqual(await who.json(),{error:'auth_unavailable'});
 assert.ok(!calls.some(c=>c.url.includes('/persona-key/check')));
});

test('AI 질문이 고르는 호출자: 확인 불가는 손님도 다른 계정도 아니다',async()=>{
 reset('throw');
 assert.deepEqual(await handler.resolveCaller(new Request(origin+'/api/storymemory-ai',{method:'POST',headers:{cookie:session}}),env),{kind:'unavailable'});
 reset('revoked');
 assert.deepEqual(await handler.resolveCaller(new Request(origin+'/api/storymemory-ai',{method:'POST',headers:{cookie:session}}),env),{kind:'invalid_persona'});
 reset('live');
 assert.deepEqual(await handler.resolveCaller(new Request(origin+'/api/storymemory-ai',{method:'POST',headers:{cookie:session}}),env),{kind:'persona',subject:SUBJECT,personaKeyId:KEY_ID});
 assert.deepEqual(await handler.resolveCaller(new Request(origin+'/api/storymemory-ai',{method:'POST'}),env),{kind:'guest',subject:null,personaKeyId:null});
 assert.equal(calls.filter(c=>c.url.includes('/persona-key/check')).length,1,'a key session checks once; a guest asks nothing');
 reset('throw');
 assert.deepEqual(await handler.resolveCaller(new Request(origin+'/api/storymemory-ai',{method:'POST',headers:{cookie:'__Host_bookai_session='+centralToken+'; '+session}}),env),{kind:'member',subject:'sub_central_fixture',personaKeyId:null});
});

test('만료된 구글 로그인 갱신 거절은 503 service_unavailable 그대로다 — 화면은 auth_unavailable 하고만 가른다',async()=>{
 const down=async url=>{
  if(url.endsWith('/.well-known/jwks.json'))return Response.json({keys:[pub]});
  if(url.endsWith('/token'))return Response.json({error:'invalid_grant'},{status:400});
  throw Error('unexpected upstream '+url);
 };
 const h=createBookAIAuth({fetcher:down,clock:()=>now});
 const refresh=await h(new Request(origin+'/auth/refresh',{method:'POST',headers:{origin,cookie:'__Host_bookai_refresh=synthetic-refresh-token'}}),env);
 assert.equal(refresh.status,503);
 assert.deepEqual(await refresh.json(),{error:'service_unavailable'});
 const who=await h(new Request(origin+'/auth/session',{headers:{cookie:'__Host_bookai_session='+centralToken}}),env);
 assert.equal(who.status,200);
 assert.equal((await who.json()).authenticated,true);
});

console.log('PASS: persona key check — live passes, revoked is 401/authenticated:false, unavailable (network/5xx/429/unreadable) is 503 auth_unavailable on session, refresh, records and ask caller, logout clears cookies, central login untouched');
