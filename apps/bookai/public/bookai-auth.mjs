import { createVerifier } from './bookai-auth-verify.mjs';
import { bookaiSignedHeaders } from './bookai-com2-signature.mjs';
import { ACCOUNT_DELETE_PATH, deleteBookAIAccount } from './bookai-account-delete.mjs';
import { PERSONA_COOKIE, PERSONA_CHECK_UNAVAILABLE, PERSONA_LOGIN_PATH, createPersonaKeyAuth } from './bookai-persona-key.mjs';
const ORIGIN='https://bookai.padiem.net', AUTH='https://auth.padiem.net', CALLBACK=ORIGIN+'/auth/callback';
const CLIENT='b61', enc=new TextEncoder(), dec=new TextDecoder();
const b64=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/=/g,'').replace(/\+/g,'-').replace(/\//g,'_');
const un64=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/').padEnd(Math.ceil(s.length/4)*4,'=')),c=>c.charCodeAt(0));
const random=()=>b64(crypto.getRandomValues(new Uint8Array(32)));
/* #9024: auth 서버는 client_assertion 의 kid 로 공개키를 고르므로, 고정 kid 대신
   비밀 JWK 의 공개 부분(x||y 64바이트) SHA-256 앞 16자(대문자) 지문으로 kid 를 고른다. */
const CLIENT_KIDS={'1C67C8CE532E871B':'b61-bookai-9b409057','A8C6889BC067F7EE':'b61-bookai-6affe050'};
async function clientKeyFingerprint(jwk){
 const bytes=new Uint8Array(64);bytes.set(un64(jwk.x),0);bytes.set(un64(jwk.y),32);
 const digest=new Uint8Array(await crypto.subtle.digest('SHA-256',bytes));
 return Array.from(digest.slice(0,8),b=>b.toString(16).padStart(2,'0')).join('').toUpperCase();
}
async function resolveClientKid(jwk,table=CLIENT_KIDS){
 if(typeof jwk.kid==='string'&&Object.values(table).includes(jwk.kid))return jwk.kid;
 const kid=table[await clientKeyFingerprint(jwk)];
 if(!kid)throw Error('unknown_client_key');
 return kid;
}
export {clientKeyFingerprint,resolveClientKid};
const cookie=(name,value,age,path='/')=>`${name}=${value}; Path=${path}; Max-Age=${age}; HttpOnly; Secure; SameSite=Lax`;
function cookies(request){const out={};for(const part of (request.headers.get('cookie')||'').split(';')){const i=part.indexOf('=');if(i>0){const k=part.slice(0,i).trim();if(Object.hasOwn(out,k))throw Error('duplicate_cookie');out[k]=part.slice(i+1).trim();}}return out;}
function keyMaterial(env){const v=env?.BOOKAI_AUTH_CLIENT_PRIVATE_JWK;if(typeof v!=='string'||!v)throw Error('auth_not_configured');return v;}
async function stateKey(env){const material=await crypto.subtle.digest('SHA-256',enc.encode('bookai-oauth-state-v1\0'+keyMaterial(env)));return crypto.subtle.importKey('raw',material,'AES-GCM',false,['encrypt','decrypt']);}
async function seal(env,data){const iv=crypto.getRandomValues(new Uint8Array(12));const cipher=await crypto.subtle.encrypt({name:'AES-GCM',iv},await stateKey(env),enc.encode(JSON.stringify(data)));return b64(iv)+'.'+b64(cipher);}
async function unseal(env,value){const p=(value||'').split('.');if(p.length!==2)throw Error('bad_state');return JSON.parse(dec.decode(await crypto.subtle.decrypt({name:'AES-GCM',iv:un64(p[0])},await stateKey(env),un64(p[1]))));}
const noStore={'cache-control':'no-store','referrer-policy':'no-referrer'};
function reply(body,status=200,headers={}){return Response.json(body,{status,headers:{...noStore,...headers}});}
function sameOrigin(req){return req.headers.get('origin')===ORIGIN;}
function withCookies(response,values){for(const v of values)response.headers.append('set-cookie',v);return response;}
export function createBookAIAuth({fetcher=fetch,clock=()=>Date.now(),clientKids=CLIENT_KIDS}={}){
 const verify=createVerifier({audience:CLIENT,fetcher,clock});
 const persona=createPersonaKeyAuth({fetcher,clock,keyMaterial,reply,cookie,sameOrigin});
 const clearLoginCookies=()=>['session','refresh','state'].map(name=>cookie('__Host_bookai_'+name,'',0));
 /* kid 계산은 성공 시 인스턴스당 한 번만 하고 캐시한다(매 요청 재계산 없음).
    실패는 캐시하지 않아 매 요청 catch 로그에 오류 이름이 남는다. */
 let kidPromise=null;
 function clientKid(env){
  if(!kidPromise){
   kidPromise=(async()=>{const kid=await resolveClientKid(JSON.parse(keyMaterial(env)),clientKids);console.log('bookai_auth_kid',kid);return kid;})();
   kidPromise.catch(()=>{kidPromise=null;});
  }
  return kidPromise;
 }
 async function assertion(env,now){
  const jwk=JSON.parse(keyMaterial(env));
  const key=await crypto.subtle.importKey('jwk',jwk,{name:'ECDSA',namedCurve:'P-256'},false,['sign']);
  const kid=await clientKid(env);
  const h=b64(enc.encode(JSON.stringify({alg:'ES256',typ:'JWT',kid})));
  const b=b64(enc.encode(JSON.stringify({iss:CLIENT,sub:CLIENT,aud:AUTH+'/token',iat:now,exp:now+120,jti:random()})));
  return h+'.'+b+'.'+b64(await crypto.subtle.sign({name:'ECDSA',hash:'SHA-256'},key,enc.encode(h+'.'+b)));
 }
 async function exchange(env,fields){const now=Math.floor(clock()/1000);const params=new URLSearchParams({client_id:CLIENT,client_assertion_type:'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',client_assertion:await assertion(env,now),...fields});const response=await fetcher(AUTH+'/token',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:params,redirect:'manual'});if(!response.ok){const error=Error('exchange_failed');error.status=response.status;throw error;}const data=await response.json();if(typeof data.access_token!=='string'||typeof data.refresh_token!=='string')throw Error('invalid_tokens');await verify(data.access_token);return data;}
 async function centralIdentity(req){const token=cookies(req).__Host_bookai_session;if(!token)return null;try{return await verify(token);}catch{return null;}}
 /* #9374: 공통 로그인 세션이 먼저, 없으면 AI 고객 키 세션.
    키가 끊겼으면 null, 확인 통로가 막혔으면 PERSONA_CHECK_UNAVAILABLE(부르는 쪽이 503 auth_unavailable 로 닫는다). */
 async function identity(req,env){const member=await centralIdentity(req);if(member)return member;return await persona.identity(env,cookies(req)[PERSONA_COOKIE]);}
 /* AI 질문 통로가 서명 주체를 고르는 데 쓰는 호출자 분류. 서명 쿠키가 있는데
    키가 끊겼거나 확인되지 않으면 손님으로 낮추지 않고 invalid_persona 로 닫는다. */
 async function resolveCaller(req,env){
  const member=await centralIdentity(req);
  if(member)return {kind:'member',subject:member.accountId,personaKeyId:null};
  let token=null;
  try{token=cookies(req)[PERSONA_COOKIE]||null;}catch{return {kind:'invalid_persona'};}
  if(!token)return {kind:'guest',subject:null,personaKeyId:null};
  const claims=await persona.read(env,token);
  if(!claims)return {kind:'invalid_persona'};
  const who=await persona.identity(env,token);
  if(who===PERSONA_CHECK_UNAVAILABLE)return {kind:'unavailable'};
  if(!who)return {kind:'invalid_persona'};
  return {kind:'persona',subject:who.accountId,personaKeyId:who.personaKeyId};
 }
 function sessionCookies(tokens){return [cookie('__Host_bookai_session',tokens.access_token,900),cookie('__Host_bookai_refresh',tokens.refresh_token,2592000)];}
 const handle=async function handle(request,env){
  const url=new URL(request.url),path=url.pathname;
  if(!['/auth/login','/auth/callback','/auth/session','/auth/refresh','/auth/logout','/api/bookai/records',ACCOUNT_DELETE_PATH,PERSONA_LOGIN_PATH].includes(path))return null;
  try{
   if(url.origin!==ORIGIN)return reply({error:'invalid_origin'},403);
   if(path===PERSONA_LOGIN_PATH)return await persona.login(request,env,clearLoginCookies);
   if(path===ACCOUNT_DELETE_PATH){
    /* #9374: 키로 연 세션에서 막는 것은 비밀번호 바꾸기·탈퇴·결제뿐이고, 탈퇴는 서버가 403 으로 막는다. */
    if(await persona.read(env,cookies(request)[PERSONA_COOKIE]))return reply({error:{code:'persona_key_session_forbidden',message:'키로 연 세션에서는 이 기능을 쓸 수 없습니다.'}},403);
    return await deleteBookAIAccount(request,env,{identity:centralIdentity,cookies,exchange,verify,sessionCookies,
     clearCookies:clearLoginCookies,withCookies,fetcher,clock});
   }
   if(path==='/auth/login'&&request.method==='GET'){
    const state=random(),verifier=random(),challenge=b64(await crypto.subtle.digest('SHA-256',enc.encode(verifier)));
    const sealed=await seal(env,{state,verifier,exp:Math.floor(clock()/1000)+600});
    const dest=new URL(AUTH+'/login');for(const [k,v] of Object.entries({client_id:CLIENT,redirect_uri:CALLBACK,state,code_challenge:challenge,code_challenge_method:'S256'}))dest.searchParams.set(k,v);
    return withCookies(new Response(null,{status:302,headers:{...noStore,location:dest.href}}),[cookie('__Host_bookai_state',sealed,600)]);
   }
   if(path==='/auth/callback'&&request.method==='GET'){
    const stateValues=url.searchParams.getAll('state'),codes=url.searchParams.getAll('code');
    if(stateValues.length!==1||codes.length!==1||!codes[0])throw Error('bad_callback');
    const state=await unseal(env,cookies(request).__Host_bookai_state);
    if(state.state!==stateValues[0]||state.exp<=Math.floor(clock()/1000)||typeof state.verifier!=='string')throw Error('bad_state');
    const tokens=await exchange(env,{grant_type:'authorization_code',code:codes[0],redirect_uri:CALLBACK,code_verifier:state.verifier});
    return withCookies(new Response(null,{status:303,headers:{...noStore,location:'/'}}),[...sessionCookies(tokens),cookie('__Host_bookai_state','',0)]);
   }
   if(path==='/auth/session'&&request.method==='GET'){
    const who=await identity(request,env);
    if(who===PERSONA_CHECK_UNAVAILABLE)return reply({error:'auth_unavailable'},503);
    return reply({authenticated:!!who,account_id:who?.accountId||null,...(who?.personaKeyId?{persona_key_id:who.personaKeyId}:{})});}
   if(path==='/auth/refresh'&&request.method==='POST'){
    if(!sameOrigin(request))return reply({error:'invalid_origin'},403);
    const refresh=cookies(request).__Host_bookai_refresh;
    if(!refresh){
     const who=await persona.identity(env,cookies(request)[PERSONA_COOKIE]);
     if(who===PERSONA_CHECK_UNAVAILABLE)return reply({error:'auth_unavailable'},503);
     return who?reply({ok:true}):reply({error:'not_authenticated'},401);
    }
    const tokens=await exchange(env,{grant_type:'refresh_token',refresh_token:refresh});return withCookies(reply({ok:true}),sessionCookies(tokens));
   }
   if(path==='/auth/logout'&&request.method==='POST'){
    if(!sameOrigin(request))return reply({error:'invalid_origin'},403);
    const refresh=cookies(request).__Host_bookai_refresh;
    if(refresh){const params=new URLSearchParams({client_id:CLIENT,client_assertion_type:'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',client_assertion:await assertion(env,Math.floor(clock()/1000)),refresh_token:refresh});const r=await fetcher(AUTH+'/logout',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:params,redirect:'manual'});if(!r.ok)throw Error('logout_failed');}
    return withCookies(reply({ok:true}),[cookie('__Host_bookai_session','',0),cookie('__Host_bookai_refresh','',0),cookie(PERSONA_COOKIE,'',0)]);
   }
   if(path==='/api/bookai/records'&&['GET','POST'].includes(request.method)){
    if(request.method==='POST'&&!sameOrigin(request))return reply({error:'invalid_origin'},403);
    const who=await identity(request,env);
    if(who===PERSONA_CHECK_UNAVAILABLE)return reply({error:'auth_unavailable'},503);
    if(!who)return reply({error:'not_authenticated'},401);
    if(typeof env.BOOKAI_COM2_SYNC_SECRET!=='string'||!env.BOOKAI_COM2_SYNC_SECRET)return reply({error:'sync_unavailable'},503);
    const body=request.method==='POST'?await request.text():'';if(enc.encode(body).length>5*1024*1024)return reply({error:'request_too_large'},413);
    if(who.expiresAt<=Math.floor(clock()/1000))return reply({error:'not_authenticated'},401);
    const target=path+url.search, headers=await bookaiSignedHeaders({method:request.method,path:target,timestamp:Math.floor(clock()/1000),subject:who.accountId,body,secret:env.BOOKAI_COM2_SYNC_SECRET});
    if(request.method==='POST')headers['content-type']='application/json';
    const upstream=await fetcher('https://chat.padiem.net'+target,{method:request.method,headers,body:request.method==='POST'?body:undefined,redirect:'manual'});
    return new Response(upstream.body,{status:upstream.status,headers:{...noStore,'content-type':upstream.headers.get('content-type')||'application/json'}});
   }
   return reply({error:'method_not_allowed'},405);
  }catch(error){console.log('bookai_auth_error', path, error && error.message, error && error.status);return reply({error:'service_unavailable'},503);}
 };
 handle.resolveCaller=resolveCaller;
 return handle;
}
