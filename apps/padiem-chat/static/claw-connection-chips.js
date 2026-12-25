/* Claw connection state: the server alone is authoritative. */
(()=>{
"use strict";
const shell=document.querySelector(".app-shell"), owner=document.querySelector(".sidebar-account");
if(!shell||!owner)return;
const ids=["pc","drive","github"], values=new Map(ids.map(x=>[x,"unknown"]));
let generation=0;
let refreshInFlight=null, refreshSequence=0;
const confirmed=new Set();
// Only display GETs use this deadline. Tool work and connector mutations do not.
const STATUS_READ_TIMEOUT_MS=3000;
const pendingDisconnect=new Set();
const english=()=>document.documentElement.lang==="en";
const message=(ko,en)=>english()?en:ko;
const home=()=>shell.dataset.state==="claw"&&document.getElementById("clawWorkspace")?.dataset.view==="general";
const signedIn=()=>owner.dataset.accountState==="signed_in";
const chip=id=>document.querySelector('[data-claw-connection="'+id+'"]');
// PC's headline is separate from its single two-position switch. Neither
// installation nor user OFF is inferred from a missing GET/heartbeat.
const pcCard=document.querySelector('[data-claw-card="computer"]');
const pcStatus=document.getElementById("clawPcCardStatus");
const pcTruth=(phase,ko,en,color)=>{
 if(!pcCard||!pcStatus)return;
 pcCard.dataset.pcPhase=phase;
 pcStatus.textContent=message(ko,en);
 if(pcStatus.style)pcStatus.style.color=color||"";
};
const pcDisplay=(state)=>{
 const api=window.PadiemPcConnectionDisplay;
 return api?api.of(state):{state,label:state,color:""};
};
const pcDisplayTruth=(state)=>{
 const d=pcDisplay(state);
 pcTruth(state,d.label,d.label,d.color);
 const el=chip("pc");
 if(el){
  el.dataset.pcConnectionState=state;
  el.setAttribute("aria-label",message("컴퓨터","Computer")+" "+d.label);
  const label=el.querySelector(".claw-connection-label");
  if(label)label.textContent=d.label;
 }
};
// Every connector card carries its truthful headline in the card's top-right
// corner, exactly like the PC card. The bottom-right keeps only the ON/OFF
// switch, so Drive/GitHub no longer stretch an "확인 불가" label under it.
const cardStatus={pc:pcStatus,drive:document.getElementById("clawDriveCardStatus"),github:document.getElementById("clawGithubCardStatus")};
const cardEl=id=>document.querySelector('[data-claw-card="'+(id==="pc"?"computer":id)+'"]');
const vocabStatus=(key,fallback)=>{const v=window.PadiemConnectorVocabulary;return v&&typeof v.status==="function"?(v.status(key)||fallback):fallback;};
const truthText=value=>value==="on"?vocabStatus("connected",message("연결되었습니다","Connected")):value==="off"?vocabStatus("disconnected",message("연결 끔","Off")):vocabStatus("checking",message("연결 확인 필요","Connection needs checking"));
const cardTruth=(id,value)=>{
 const card=cardEl(id);if(card)card.dataset.connectionPhase=value;
 const el=cardStatus[id];if(el){
  el.textContent=truthText(value);
  if(el.style)el.style.color=value==="on"?"var(--success)":"var(--muted)";
 }
};
const pairingPresent=()=>{
 const flow=window.PadiemPcConnectFlow;
 if(!flow||typeof flow.current!=="function")return false;
 try{
  const snapshot=flow.current();
  return Boolean(snapshot)&&snapshot.endpointMissing!==true;
 }catch(_error){return false;}
};
const pairingSnapshot=()=>{
 if(!pairingPresent())return null;
 try{
  const snapshot=window.PadiemPcConnectFlow.current();
  if(!snapshot||typeof snapshot.read!=="string"||snapshot.read==="idle")return null;
  return snapshot;
 }catch(_error){return null;}
};
let pcUsagePaused=false;
const failedCopy=()=>({ko:vocabStatus("failed","확인 실패 · 다시 시도"),en:vocabStatus("failed","Check failed · Try again")});
const SERVER_STATES=["ready","preparing","offline","paused","none","check_failed"];
const applyPcPairing=snapshot=>{
 if(!snapshot||!pcCard||!pcStatus)return false;
 const failed=snapshot.read==="unavailable"||snapshot.read==="not_ready";
 const state=failed?"check_failed":(typeof snapshot.connection_state==="string"?snapshot.connection_state:snapshot.state);
 if(state==="checking"||state==="idle"){
  set("pc","unknown");
  pcDisplayTruth("checking");
  return true;
 }
 if(snapshot.read==="login"){set("pc","unknown");pcDisplayTruth(state);return true;}
 if(!SERVER_STATES.includes(state))return false;
 const d=pcDisplay(state);
 if(state==="ready"||state==="preparing"){
  set("pc","on");
  pcDisplayTruth(state);
  return true;
 }
 if(state==="paused"){
  set("pc","off");
  const chipPc=chip("pc");if(chipPc)chipPc.dataset.pcPaused="true";
  pcDisplayTruth(state);
  return true;
 }
 if(state==="offline"||state==="none"){
  set("pc","off");
  pcDisplayTruth(state);
  return true;
 }
 if(state==="check_failed"){
  set("pc","unknown");
  pcDisplayTruth(state);
  return true;
 }
 return false;
};
window.addEventListener("padiem:pc-pairing-state",event=>{
 const detail=event&&event.detail?event.detail:null;
 if(detail&&detail.endpointMissing===true)return;
 applyPcPairing(detail||pairingSnapshot());
});

function set(id,value){
 if(!["on","off","unknown"].includes(value))value="unknown";
 values.set(id,value);
 if(value==="unknown")confirmed.delete(id);else confirmed.add(id);
 const element=chip(id);if(!element)return;
 delete element.dataset.connectionStale;
 if(id==="github"&&value==="unknown")delete element.dataset.connectionLinked;
 if(id==="pc"){
  // The OFF light requires a separately verified user pause. Mere absence
  // of a heartbeat or an unenrolled device is never a red OFF selection.
  element.dataset.pcPaused="false";
 }
 const display=value==="on"?"ON":value==="off"?"OFF":message("확인 불가","Unavailable");
 const label=element.querySelector(".claw-connection-label");
 if(label)label.textContent=display;else element.textContent=display;
 element.dataset.connectionState=value;
 element.setAttribute("aria-label",(id==="pc"?message("컴퓨터","Computer"):id==="drive"?"Google Drive":"GitHub")+" "+display);
 cardTruth(id,value);
}
const reset=()=>{pcUsagePaused=false;ids.forEach(id=>set(id,"unknown"));pcTruth("unknown",vocabStatus("checking","\uC5F0\uACB0 \uD655\uC778 \uD544\uC694"),"Connection needs checking");const gh=chip("github");if(gh)delete gh.dataset.connectionLinked;};
const guestHint=()=>{
 if(!home()||signedIn())return;
 pcTruth("login_required","\uB85C\uADF8\uC778\uD558\uC138\uC694","Sign in first");
 ["drive","github"].forEach(id=>{const el=cardStatus[id];if(el)el.textContent=message("\uB85C\uADF8\uC778\uD558\uC138\uC694","Sign in first");});
};
const feedback=(ko,en)=>{const el=document.getElementById("clawConnectionFeedback");if(!el)return;el.textContent=message(ko,en);el.hidden=false;};
async function read(url,method="GET"){
 const controller=new AbortController();
 let ownDeadline=false;
 const timer=setTimeout(()=>{ownDeadline=true;controller.abort();},STATUS_READ_TIMEOUT_MS);
 try{
  const r=await fetch(url,{method,credentials:"same-origin",cache:"no-store",headers:{Accept:"application/json"},signal:controller.signal});
  if(!r.ok){const error=Error("no authority");error.sessionDenied=r.status===401||r.status===403;throw error;}
  const s=await r.text();if(controller.signal.aborted)throw Error("read expired");
  if(s.length>32768)throw Error("oversized");return JSON.parse(s);
 }catch(error){
  // A deadline that passes without an answer is told apart from a request
  // the page stopped: the first faces the failure rule, the second keeps
  // 확인 중… and is never shown as failed.
  if(ownDeadline){const expired=Error("read timeout");expired.timedOut=true;throw expired;}
  if(controller.signal.aborted||error?.name==="AbortError"){const aborted=Error("read aborted");aborted.selfAborted=true;throw aborted;}
  throw error;
 }finally{clearTimeout(timer);}
}
function checking(id){
 if(!confirmed.has(id)){set(id,"unknown");return;}
 // Previous text is presentation only. A stale ON/OFF never chooses a
 // disconnect/pause action while the current canonical read is pending.
 values.set(id,"unknown");
 const element=chip(id);if(element){element.dataset.connectionState="unknown";element.dataset.connectionStale="true";}
 if(id==="pc"&&element)element.dataset.pcPaused="false";
 if(id==="github"&&element)delete element.dataset.connectionLinked;
 const copy=window.__padiemLocale?.text?.("connection-previous-checking");
 if(cardStatus[id])cardStatus[id].textContent=copy&&copy!=="connection-previous-checking"?copy:message("이전 상태 · 다시 확인 중","Previous status · checking again");
}
async function refresh({force=false}={}){
 if(!home()||!signedIn()){reset();guestHint();return;}
 if(refreshInFlight&&!force)return refreshInFlight;
 const current=generation, sequence=++refreshSequence;
 ids.forEach(checking);
 const pairingNow=pairingSnapshot();
 if(pairingNow)applyPcPairing(pairingNow);
 const paint=(index,value)=>{
 if(current!==generation||sequence!==refreshSequence||!home()||!signedIn())return;
 const result=[{status:"pending"},{status:"pending"},{status:"pending"}];
 result[index]={status:"fulfilled",value};
 if(result[0].status==="fulfilled"){
  if(pairingPresent()){
   const pairing=pairingSnapshot();
   if(pairing)applyPcPairing(pairing);
   return;
  }
  const d=result[0].value;
  if(d?.ok===true&&d.available===true&&d.ownerScoped===true&&Array.isArray(d.devices)&&d.devices.length<=25){
   if(d.usagePaused===true&&d.devices.length){
    // The canonical Broker persisted the owner OFF choice and blocks
    // command enqueue/poll/admission; an offline heartbeat cannot fake it.
    set("pc","off");
    chip("pc").dataset.pcPaused="true";
    pcTruth("paused",vocabStatus("paused","일시 중지"),"Paused");
   }else if(!d.devices.length){
    set("pc","off");
    pcTruth("unregistered",vocabStatus("disconnected","C5F0-ACB0-D558-C138-C694"),vocabStatus("disconnected","Connect your computer"));
   }else{
    const isPhone=x=>{const p=typeof x?.platform==="string"?x.platform.trim().toLowerCase():"";return p==="android"||p==="phone"||p==="휴대폰";};
    const records=d.devices.map(x=>x?.projection&&typeof x.projection==="object"?x.projection:x).filter(x=>!isPhone(x));
    if(!records.length){
     set("pc","off");
     pcTruth("unregistered",vocabStatus("disconnected","C5F0-ACB0-D558-C138-C694"),vocabStatus("disconnected","Connect your computer"));
    }else if(records.some(x=>x?.state==="CONNECTED"&&x.usable===true&&x.revoked!==true&&x.expired!==true)){
     set("pc","on");
     pcTruth("online",vocabStatus("connected","C5F0-ACB0-B418-C5C8-C2B5-B2C8-B2E4"),vocabStatus("connected","Connected"));
    }else if(records.every(x=>x&&["PAIRING","OFFLINE","REVOKED","ACTION_REQUIRED"].includes(x.state))){
     // One generic line cannot help anyone: a revoked binding, an expired
     // credential, a PC that is simply offline and a Mesh target whose online
     // state was never observed are four different problems with four
     // different fixes. The server already distinguishes them, so the card
     // names the real one.
     set("pc","off");
     if(records.every(x=>x?.revoked===true)){
      pcTruth("revoked","연결이 철회되었습니다 · 다시 연결해 주세요","Connection revoked · reconnect needed");
     }else if(records.every(x=>x?.expired===true)){
      pcTruth("expired","인증이 만료되었습니다 · 다시 연결해 주세요","Credential expired · reconnect needed");
     }else if(records.every(x=>x?.state==="ACTION_REQUIRED")){
      pcTruth("executable","실행 대상 준비 · 온라인 상태 미확인","Execution target ready · online status unverified");
     }else{
      pcTruth("offline",records.every(x=>x?.state==="OFFLINE")?vocabStatus("offline","현재 연결 끊김"):vocabStatus("checking","확인 중…"),"Connection needs checking");
     }
    }
   }
  }
 }
 if(result[1].status==="fulfilled"){
  const d=result[1].value;
  if(d?.workspace_state_authority===true&&Array.isArray(d.connectors)){
   const rows=d.connectors.filter(x=>x?.connector_id==="connector:google:drive@1");
   if(rows.length===1&&rows[0].workspace_state==="connected")set("drive","on");
   else if(rows.length===1&&rows[0].workspace_state==="not_connected")set("drive","off");
  }
 }
 if(result[2].status==="fulfilled"){
  const github=result[2].value;
  if(github?.ok===true&&["on","off"].includes(github.state)){
   set("github",github.state);
   const gh=chip("github");if(gh)gh.dataset.connectionLinked=github.linked===true?"true":"false";
   if(github.state==="off"&&github.linked===true&&cardStatus.github)cardStatus.github.textContent=vocabStatus("paused",message("일시 중지","Paused"));
  }
 }
 };
 // Fast cards paint as soon as their own read finishes. One slow connector
 // cannot hold the PC or Drive card, and focus events share the current read.
 const DEVICES_URL="/api/claw/local-access/devices";
 // The device manager (claw-device-manager.js) is the directory owner and
 // publishes both its open read and its last confirmed snapshot. Sharing that
 // removes the second connection this screen used to open to the same
 // endpoint. A snapshot older than a few seconds is not used, so a later focus
 // still reads fresh truth.
 const DEVICES_SHARED_WINDOW_MS=5000;
 async function readDevices(force){
  const shared=force?null:window.PadiemClawDeviceDirectoryRead;
  if(typeof shared==="function"){
   let snapshot=null;
   try{snapshot=await shared();}catch(_error){snapshot=null;}
   if(snapshot&&snapshot.readCompleted===true
     &&typeof snapshot.updatedAt==="number"
     &&Date.now()-snapshot.updatedAt<DEVICES_SHARED_WINDOW_MS){
    return {
     ok:snapshot.available===true&&snapshot.ownerScoped===true,
     available:snapshot.available===true,
     ownerScoped:snapshot.ownerScoped===true,
     usagePaused:snapshot.usagePaused===true,
     devices:Array.isArray(snapshot.devices)?snapshot.devices:[],
    };
   }
  }
  return read(DEVICES_URL);
 }
 const reads=[DEVICES_URL,"/api/connectors/status","/api/connectors/github/status"];
 // A forced refresh follows a write (pause/resume), so it must ask the server
 // rather than reuse a snapshot taken before the write. The pairing snapshot
 // is the default PC source; the broker directory stays only the legacy
 // fallback for pages that do not load the connect flow.
 const readOne=url=>url===DEVICES_URL
  ?(pairingNow?Promise.resolve(pairingNow):readDevices(force))
  :read(url);
  const staleText=id=>{
  const copy=window.__padiemLocale?.text?.("connection-previous-stale");
  if(cardStatus[id])cardStatus[id].textContent=copy&&copy!=="connection-previous-stale"?copy:message("이전 상태 · 새로고침 필요","Previous status · refresh needed");
 };
 const checkingText=id=>{
  if(id==="pc"){set("pc","unknown");pcTruth("checking","확인 중…","Checking…");}
  else set(id,"unknown");
 };
 const failedText=id=>{
  const copy=failedCopy();
  if(id==="pc"){set("pc","unknown");pcTruth("failed",copy.ko,copy.en);return;}
  set(id,"unknown");
  if(cardStatus[id])cardStatus[id].textContent=message(copy.ko,copy.en);
 };
 const retried=new Set();
 const handleError=(url,index,error)=>{
  if(current!==generation||sequence!==refreshSequence)return;
  const id=ids[index];
  if(error.sessionDenied)set(id,"unknown");
  else if(id==="pc"&&pairingPresent())return;
  else if(error.timedOut){
   // A deadline with a confirmed value keeps it; without one, one automatic
   // re-read runs while the surface stays on 확인 중…, and then it fails.
   if(confirmed.has(id)){staleText(id);return;}
   if(!retried.has(id)){
    retried.add(id);
    checkingText(id);
    return read(url).then(value=>paint(index,value))
     .catch(next=>{handleError(url,index,next);});
   }
   failedText(id);
  }
  else if(error.selfAborted){
   if(confirmed.has(id))staleText(id);else checkingText(id);
  }
  else if(id==="pc"&&!confirmed.has(id))failedText(id);
  else if(confirmed.has(id))staleText(id);
 };
 const pending=Promise.allSettled(reads.map((url,index)=>readOne(url).then(value=>paint(index,value)).catch(error=>handleError(url,index,error))));
 refreshInFlight=pending;
 try{await pending;}finally{if(refreshInFlight===pending)refreshInFlight=null;}
}
async function disconnectDrive(){
 if(pendingDisconnect.has("drive"))return;
 pendingDisconnect.add("drive");
 const button=chip("drive");
 if(button)button.disabled=true;
 try{
  const response=await fetch("/api/connectors/google/drive/disconnect",{
   method:"POST",credentials:"same-origin",cache:"no-store",
   headers:{Accept:"application/json","Content-Type":"application/json"}
  });
  const payload=await response.json();
  if(!response.ok||payload?.ok!==true||payload.state!=="off")throw Error("disconnect not certified");
  await refresh({force:true}); // Only canonical GET may change the visible ON/OFF state.
  feedback("구글 드라이브 연결을 해제했습니다.","Google Drive was disconnected.");
 }catch(_error){
  await refresh({force:true});
  feedback("구글 드라이브 연결 해제에 실패했습니다. 연결 상태를 다시 확인해 주세요.",
    "Drive disconnect failed. Please check the connection status.");
 }finally{
  pendingDisconnect.delete("drive");
  if(button)button.disabled=false;
 }
}
async function setGithubUsage(enabled){
 if(pendingDisconnect.has("github"))return;
 pendingDisconnect.add("github");
 const button=chip("github");if(button)button.disabled=true;
 try{
  const response=await fetch(enabled?"/api/connectors/github/resume":"/api/connectors/github/pause",{
   method:"POST",credentials:"same-origin",cache:"no-store",
   headers:{Accept:"application/json","Content-Type":"application/json"}
  });
  const payload=await response.json();
  if(!response.ok||payload?.ok!==true||payload.state!==(enabled?"on":"off"))throw Error("github state not verified");
  await refresh({force:true});
  feedback(enabled?"GitHub 사용을 다시 시작했습니다.":"GitHub 사용을 일시 중지했습니다.",
           enabled?"GitHub resumed.":"GitHub paused.");
 }catch(_error){
  await refresh({force:true});
  feedback("GitHub 연결 해제에 실패했습니다. 연결 상태를 다시 확인해 주세요.","GitHub state change failed. Please check connection status.");
 }finally{
  pendingDisconnect.delete("github");if(button)button.disabled=false;
 }
}
async function setPcUsage(paused){
 if(pendingDisconnect.has("pc"))return;
 pendingDisconnect.add("pc");
 const button=chip("pc");
 if(button)button.disabled=true;
 pcTruth(paused?"stopping":"connecting",
   paused?"\uC5F0\uACB0 \uC911\uC9C0 \uC911...":"\uC5F0\uACB0 \uC911...",
   paused?"Stopping PC tasks...":"Resuming PC tasks...");
 try{
  const flow=window.PadiemPcConnectFlow;
  const pairing=pairingSnapshot();
  if(flow&&pairing){
   const links=Array.isArray(pairing.links)?pairing.links:[];
   const link=links.find(item=>item&&item.link_id&&item.device_kind!=="phone"&&(
    paused?(item.state==="active"&&item.connection_state!=="paused")
      :(item.state==="paused"||item.connection_state==="paused")));
   if(!link)throw Error("pc_link_missing");
   const receipt=await read("/api/pc/pairings/"+encodeURIComponent(link.link_id)
    +(paused?"/pause":"/resume"),"POST");
   if(receipt?.ok!==true||receipt.link?.state!==(paused?"paused":"active"))
    throw Error("pc_link_pause_unverified");
   if(typeof flow.refresh==="function")await flow.refresh();
   const fresh=pairingSnapshot();
   if(fresh)applyPcPairing(fresh);else await refresh({force:true});
  }else{
   const response=await fetch(paused?"/api/claw/local-access/devices/pause":
     "/api/claw/local-access/devices/resume",{
     method:"POST",mode:"same-origin",credentials:"same-origin",
     cache:"no-store",headers:{Accept:"application/json"}
   });
   if(!response.ok)throw Error("pc_usage_write_denied");
   const raw=await response.text();
   if(raw.length>4096)throw Error("pc_usage_oversize");
   const receipt=JSON.parse(raw);
   if(receipt?.ok!==true||receipt.usagePaused!==paused)
     throw Error("pc_usage_unverified");
   await refresh({force:true}); // Only the canonical Broker readback can illuminate OFF.
  }
  if(chip("pc")?.dataset.pcPaused!==(paused?"true":"false"))
   throw Error("pc_usage_readback_mismatch");
  if(!paused&&values.get("pc")!=="on")
   document.getElementById("clawComputerWorkspace")?.click();
 }catch(_error){
  await refresh({force:true});
  feedback("\uCEF4\uD4E8\uD130 \uC5F0\uACB0 \uC124\uC815\uC744 \uD655\uC778\uD558\uC9C0 \uBABB\uD588\uC2B5\uB2C8\uB2E4. \uAE30\uC874 \uC0C1\uD0DC\uB97C \uC720\uC9C0\uD569\uB2C8\uB2E4.",
    "PC setting could not be verified. Previous state retained.");
 }finally{
  pendingDisconnect.delete("pc");
  if(button)button.disabled=false;
 }
}
ids.forEach(id=>chip(id)?.addEventListener("click",event=>{
 // One PC switch, two visible labels. Its activation MUST NOT bubble to
 // the enclosing card and accidentally reconnect immediately after OFF.
 if(id==="pc"){
  event.preventDefault();
  event.stopPropagation();
  if(!home())return;
  if(!signedIn()){
   // Reuse the primary PC card's canonical login gate (and its visible note).
   document.getElementById("clawComputerWorkspace")?.click();
   return;
  }
  const state=values.get("pc");
  const paused=chip("pc")?.dataset.pcPaused==="true";
  // Keyboard activation toggles the single control; pointer hit targets
  // the explicit ON or OFF half without creating a second control.
  const target=event.detail===0?(paused?"on":state==="on"?"off":"on"):
    event.target?.closest?.(".claw-state-off")?"off":"on";
  if(target==="off"){
   if(!paused)void setPcUsage(true);
   return;
  }
  if(paused){void setPcUsage(false);return;}
  if(state==="on")return;
  pcTruth("connecting","\uC5F0\uACB0 \uC911...","Connecting...");
  document.getElementById("clawComputerWorkspace")?.click();
  return;
 }

 if(!home())return;
 const state=values.get(id);
 if(state==="on"&&id==="drive"){
  // OFF is a temporary pause, not credential revocation. The Google authority
  // has no reversible pause operation yet; never silently delete its grant.
  feedback("Google 권한은 잠시 멈출 수 없어요. 완전히 끊으려면 Google 계정 > 보안 > 타사 앱에서 해제하세요.",
    "Google permissions cannot be paused. To revoke them, open Google Account > Security > third-party apps.");
  const feedbackEl=document.getElementById("clawConnectionFeedback");
  if(feedbackEl){
   const revokeLink=document.createElement("a");
   revokeLink.href="https://myaccount.google.com/connections";
   revokeLink.target="_blank";
   revokeLink.rel="noopener noreferrer";
   revokeLink.textContent=message("Google 계정 보안 설정 열기","Open Google Account security");
   feedbackEl.append(document.createTextNode(" "),revokeLink);
  }
  return;
 }
 if(state==="on"&&id==="github"){
  if(signedIn())void setGithubUsage(false);
  else feedback("연결하려면 로그인해 주세요.","Sign in to manage connections.");
  return;
 }
 if(state==="on"){
  // PC currently lacks a reviewed disconnect endpoint.
  feedback("안전한 연결 해제 기능이 아직 제공되지 않습니다. 연결은 유지됩니다.",
    "A reviewed disconnect action is not available yet. The connection stays ON.");
  return;
 }
 if(!signedIn()){
  const login=document.getElementById("loginButton");
  if(login&&!login.hidden&&login.textContent?.trim())login.click();
  feedback("연결하려면 로그인해 주세요.","Sign in to connect.");
  return;
 }
 if(id==="github"){
  if(chip("github")?.dataset.connectionLinked==="true")void setGithubUsage(true);
  else window.location.assign("/api/connectors/github/start");
  return;
 }
 const target=id==="pc"?"clawComputerWorkspace":"clawDriveWorkspace";
 document.getElementById(target)?.click();
 if(state==="unknown")feedback("연결 상태를 확인할 수 없습니다. 연결 관리에서 확인해 주세요.",
    "Connection status is unavailable. Please check Connectors.");
}));
const invalidate=event=>{
 ++generation;++refreshSequence;refreshInFlight=null;reset();
 if(event?.detail?.authenticated===false){guestHint();return;}
 if(home()&&signedIn())void refresh();else guestHint();
};
// Unrelated repaints write the same shell/account attributes again; only a
// real change of state invalidates an in-flight read (a silent reset would
// otherwise restart the deadline forever and keep 확인 중… on screen).
let observedShellState=shell.dataset.state, observedAccountState=owner.dataset.accountState;
const observer=new MutationObserver(()=>{
 const nextShell=shell.dataset.state, nextAccount=owner.dataset.accountState;
 if(nextShell===observedShellState&&nextAccount===observedAccountState)return;
 observedShellState=nextShell;observedAccountState=nextAccount;
 invalidate();
});
observer.observe(shell,{attributes:true,attributeFilter:["data-state"]});
observer.observe(owner,{attributes:true,attributeFilter:["data-account-state"]});
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&home())void refresh();});
window.addEventListener("focus",()=>{if(home())void refresh();});
for(const name of ["padiem:auth-state","padiem:auth-changed","padiem:account-changed"])window.addEventListener(name,invalidate);
if(pairingPresent()){const pairing=pairingSnapshot();if(pairing)applyPcPairing(pairing);}
if(home())void refresh();
})();
