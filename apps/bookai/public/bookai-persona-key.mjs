// #9374: AI 고객 키로 북AI 에 들어가기. 키 저장소는 Chat 의 것을 그대로 쓰고, 이 Worker 는 컴2 에 서명 요청으로
// 키를 확인한 뒤 북AI 전용 서명 쿠키를 낸다. 키 원본은 컴2로 가는 요청 본문에만 있고 쿠키·응답·로그에 없다.
import {com2SignedHeaders} from './com2-hmac.mjs';

export const PERSONA_LOGIN_PATH='/api/auth/persona-key';
export const PERSONA_COOKIE='__Host_bookai_persona';
const COM2='https://chat.padiem.net', LOGIN_UPSTREAM='/api/bookai/persona-key/login', CHECK_UPSTREAM='/api/bookai/persona-key/check';
const GATE_SUBJECT='sub_bookai_persona_key_gate'; // 컴2 가 이 통로에만 받는 고정 서명 주체
const SESSION_SECONDS=7*24*3600; // tier-limit-keep: 6 키 세션 쿠키 수명(Chat 키 세션과 같은 7일), 끊기는 요청마다 컴2에서 확인한다
const MAX_BODY_BYTES=1024, MAX_KEY_CHARS=128; // tier-limit-keep: 3 컴2 통로가 받는 크기
const enc=new TextEncoder(), dec=new TextDecoder('utf-8',{fatal:true});
const b64=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/=/g,'').replace(/\+/g,'-').replace(/\//g,'_');
const un64=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/').padEnd(Math.ceil(s.length/4)*4,'=')),c=>c.charCodeAt(0));
const invalid=(reply)=>reply({error:{code:'persona_key_invalid'}},401);
const personaError=(reply,code,status)=>reply({error:{code}},status);
/* 키 확인의 '확인 불가': 컴2 확인 통로에 닿지 못했거나(네트워크 오류·시간 초과) 답을 이해할 수 없을 때
   (5xx·429·모양이 다른 본문). 키가 끊겼다는 분명한 답과 구분한다 — 부르는 쪽이 이 값이면 503 auth_unavailable 로 닫는다. */
export const PERSONA_CHECK_UNAVAILABLE=Object.freeze({unavailable:true});

export function createPersonaKeyAuth({fetcher,clock,keyMaterial,reply,cookie,sameOrigin}){
 async function sessionKey(env){
  const material=await crypto.subtle.digest('SHA-256',enc.encode('bookai-persona-session-v1\0'+keyMaterial(env)));
  return crypto.subtle.importKey('raw',material,{name:'HMAC',hash:'SHA-256'},false,['sign','verify']);
 }
 async function seal(env,claims){
  const body=b64(enc.encode(JSON.stringify(claims)));
  return 'v1.'+body+'.'+b64(await crypto.subtle.sign('HMAC',await sessionKey(env),enc.encode('v1.'+body)));
 }
 /* 서명과 수명만 본다(끊김은 보지 않는다). 모양이 틀리거나 서명이 다르거나 만료면 null. */
 async function read(env,token){
  if(typeof token!=='string')return null;
  const p=token.split('.');
  if(p.length!==3||p[0]!=='v1'||!/^[A-Za-z0-9_-]+$/.test(p[1])||!/^[A-Za-z0-9_-]+$/.test(p[2]))return null;
  try{
   if(!await crypto.subtle.verify('HMAC',await sessionKey(env),un64(p[2]),enc.encode('v1.'+p[1])))return null;
   const c=JSON.parse(dec.decode(un64(p[1])));
   if(!c||typeof c!=='object'||!/^sub_[A-Za-z0-9_-]{1,128}$/.test(c.a)||!/^pkey_[0-9a-f]{32}$/.test(c.k)||!Number.isSafeInteger(c.e)||c.e<=Math.floor(clock()/1000))return null;
   return c;
  }catch{return null;}
 }
 async function com2(env,path,payload){
  const body=JSON.stringify(payload);
  const signed=await com2SignedHeaders({method:'POST',path,timestamp:Math.floor(clock()/1000),subject:GATE_SUBJECT,body,secret:env.BOOKAI_COM2_SYNC_SECRET});
  return fetcher(COM2+path,{method:'POST',headers:{...signed,'content-type':'application/json'},body,redirect:'manual'});
 }
 /* 키 세션 확인. 셋 중 하나를 돌려준다.
    - 신원: 컴2 가 그 키가 살아 있다고 답했다(live:true).
    - null: 인증 안 됨 — 쿠키 모양·서명·만료가 틀리거나, 컴2 가 키가 끊겼거나 없다고 분명히 답했다(live:false).
    - PERSONA_CHECK_UNAVAILABLE: 확인 불가 — 통로에 닿지 못했거나 5xx·429·읽을 수 없는 답. 키 상태를 모르니 인증으로도, 끊김으로도 보지 않는다. */
 async function identity(env,token){
  const claims=await read(env,token);
  if(!claims)return null;
  if(typeof env.BOOKAI_COM2_SYNC_SECRET!=='string'||!env.BOOKAI_COM2_SYNC_SECRET)return PERSONA_CHECK_UNAVAILABLE;
  let upstream;
  try{upstream=await com2(env,CHECK_UPSTREAM,{key_id:claims.k});}catch{return PERSONA_CHECK_UNAVAILABLE;}
  if(upstream.status!==200)return PERSONA_CHECK_UNAVAILABLE;
  let data=null;
  try{data=await upstream.json();}catch{return PERSONA_CHECK_UNAVAILABLE;}
  if(data?.live===true)return Object.freeze({subject:claims.k,accountId:claims.a,sessionId:claims.k,expiresAt:claims.e,personaKeyId:claims.k});
  /* 컴2 check 는 끊겼거나 없는 키에 {live:false} 를 준다. 그 답만 '인증 안 됨'이다. */
  if(data?.live===false)return null;
  return PERSONA_CHECK_UNAVAILABLE;
 }
 async function readBody(request){
  if(request.headers.get('content-type')?.split(';')[0].trim().toLowerCase()!=='application/json')return null;
  const declared=Number(request.headers.get('content-length')||'0');
  if(declared>MAX_BODY_BYTES)return null;
  const text=await request.text();
  if(enc.encode(text).length>MAX_BODY_BYTES)return null;
  try{
   const data=JSON.parse(text);
   return data&&typeof data==='object'&&!Array.isArray(data)&&Object.keys(data).length===1&&typeof data.key==='string'&&data.key.length<=MAX_KEY_CHARS?data.key:null;
  }catch{return null;}
 }
 async function login(request,env,clearCookies){
  if(request.method!=='POST')return personaError(reply,'method_not_allowed',405);
  if(!sameOrigin(request))return personaError(reply,'invalid_origin',403);
  if(typeof env.BOOKAI_COM2_SYNC_SECRET!=='string'||!env.BOOKAI_COM2_SYNC_SECRET)return personaError(reply,'auth_unavailable',503);
  const key=await readBody(request);
  if(key===null)return invalid(reply);
  let upstream;
  try{upstream=await com2(env,LOGIN_UPSTREAM,{key,ip:request.headers.get('cf-connecting-ip')||'unavailable'});}
  catch{return personaError(reply,'auth_unavailable',503);}
  if(upstream.status===401)return invalid(reply);
  if(upstream.status===429)return personaError(reply,'persona_key_rate_limited',429);
  if(upstream.status!==200)return personaError(reply,'auth_unavailable',503);
  let data=null;
  try{data=await upstream.json();}catch{/* 모양이 틀린 답은 아래에서 503 */}
  if(data?.ok!==true||!/^sub_[A-Za-z0-9_-]{1,128}$/.test(data.subject)||!/^pkey_[0-9a-f]{32}$/.test(data.key_id)||typeof data.display_name!=='string')return personaError(reply,'auth_unavailable',503);
  const expires=Math.floor(clock()/1000)+SESSION_SECONDS;
  const response=reply({ok:true,account:{display_name:data.display_name,ai_customer:true},session_expires_at:new Date(expires*1000).toISOString().replace('.000Z','Z')});
  response.headers.append('set-cookie',cookie(PERSONA_COOKIE,await seal(env,{a:data.subject,k:data.key_id,e:expires}),SESSION_SECONDS));
  for(const value of clearCookies())response.headers.append('set-cookie',value); // 한 브라우저에는 한 로그인만 둔다
  return response;
 }
 return {login,identity,read};
}
