/* ===== B61 #1337 R1 · Locator + Reading Progress private module ===== */
/* 261106 · 읽은 범위를 "작품별 실제로 연 장(unit_key) 집합"으로도 기록한다.
   furthest/ceiling 은 호환용으로 그대로 두고, 처음 읽어요 모드의 판정은
   opened_units 집합을 쓴다. 읽기 방식(browse|first_read)도 책마다 같은
   레코드에 저장한다 (BookAIStorage works 동기화 규칙 승계). */
(function(){
'use strict';
var STORAGE_KEY='storymemory.readingProgress.v1';
var VERSION=1;
var READING_MODES=['browse','first_read'];
var MAX_OPENED_UNITS=512;
var MAX_UNIT_KEY=160; // tier-limit-keep: 3 장 열쇠·자리 길이 상한(받는 쪽 한계)
function unitKeyOfLocator(locator){
  try{
    var p=String(locator||'').split(':');
    if(!p[0]) return null;
    return p[0]==='bible'? p.slice(0,4).join(':') : p.slice(0,3).join(':');
  }catch(_){ return null; }
}
function sanitizeOpenedUnits(raw){
  if(!Array.isArray(raw)) return [];
  var out=[];
  var seen=new Set();
  for(var i=0;i<raw.length && out.length<MAX_OPENED_UNITS;i++){
    var v=raw[i];
    if(typeof v!=='string' || !v || v.length>160) continue;
    if(seen.has(v)) continue;
    seen.add(v);
    out.push(v);
  }
  return out;
}
/* 261228 · 장마다 실제로 읽은 마지막 자리. { 장(unit_key): 그 장에서 가장 멀리 본 locator }
   모양만 통과시키고, 장과 locator 가 맞지 않으면 버린다. 개수 상한은 opened_units 와 같다. */
function sanitizeUnitFurthest(raw){
  if(!raw||typeof raw!=='object'||Array.isArray(raw)) return {};
  var out={}; var count=0;
  for(var k in raw){
    if(!Object.prototype.hasOwnProperty.call(raw,k)) continue;
    if(count>=MAX_OPENED_UNITS) break;
    if(typeof k!=='string'||!k||k.length>MAX_UNIT_KEY) continue;
    var v=raw[k];
    if(typeof v!=='string'||!v||v.length>MAX_UNIT_KEY) continue;
    if(unitKeyOfLocator(v)!==k) continue;
    out[k]=v; count++;
  }
  return out;
}
var BIBLE_BOOK_ORDER=['GEN','EXO','LEV','NUM','DEU','JOS','JDG','RUT','1SA','2SA','1KI','2KI','1CH','2CH','EZR','NEH','EST','JOB','PSA','PRO','ECC','SNG','ISA','JER','LAM','EZE','DAN','HOS','JOL','AMO','OBA','JON','MIC','NAM','HAB','ZEP','HAG','ZEC','MAL','MAT','MRK','LUK','JHN','ACT','ROM','1CO','2CO','GAL','EPH','PHP','COL','1TH','2TH','1TI','2TI','TIT','PHM','HEB','JAS','1PE','2PE','1JN','2JN','3JN','JUD','REV'];
var BOOK_ORDER_MAP={}; BIBLE_BOOK_ORDER.forEach(function(code,i){ BOOK_ORDER_MAP[code]=i; });
/* B61 #1897 · prerequisite fix · the shipped bible-web corpus spells Ezekiel
   EZK, which was the only book code absent from BIBLE_BOOK_ORDER. parseToken
   then returned kind 'str', the comparator fell back to localeCompare, and
   'EZK' < 'GEN' judged all 1273 Ezekiel passages INSIDE a GEN ceiling. Alias
   EZK to the EZE slot so it is classified kind 'book' and compared by book
   order. Product-local locator grammar only; core/engine/B14 untouched. */
if(BOOK_ORDER_MAP.hasOwnProperty('EZE')) BOOK_ORDER_MAP['EZK']=BOOK_ORDER_MAP['EZE'];
function isBibleBook(code){ return BOOK_ORDER_MAP.hasOwnProperty(code); }
var DIVINE_ORDER=['inferno','purgatorio','paradiso'];
var DIVINE_ORDER_MAP={}; DIVINE_ORDER.forEach(function(n,i){ DIVINE_ORDER_MAP[n]=i; DIVINE_ORDER_MAP[n.toLowerCase()]=i; });
function isDivineUnit(code){ return DIVINE_ORDER_MAP.hasOwnProperty(String(code).toLowerCase()); }
function locatorWorkFamily(locator){
  if(!locator) return null;
  var s=String(locator).toLowerCase();
  // Canonical StoryMemory locators use ':' as the structural delimiter.
  // Preserve '-' inside the work slug (e.g. paradise-lost, crime-and-punishment).
  var p=s.split(':');
  var first=p[0]||'';
  if(first==='bible') return 'bible-web';
  if(isBibleBook(first.toUpperCase())) return 'bible-web';
  if(first==='inferno'||first==='purgatorio'||first==='paradiso') return 'divine-comedy';
  var known={'iliad':'iliad','odyssey':'odyssey','aeneid':'aeneid','metamorphoses':'metamorphoses','paradise-lost':'paradise-lost','divine-comedy':'divine-comedy','crime-and-punishment':'crime-and-punishment','pride-and-prejudice':'pride-and-prejudice','alice-in-wonderland':'alice-in-wonderland'};
  if(known[first]) return known[first];
  return first;
}
function isLocatorCompatibleWithWork(locator, workKey){
  if(!locator || !workKey) return false;
  var fam=locatorWorkFamily(locator);
  var wk=String(workKey).toLowerCase();
  if(/^work[a-z0-9]*$/i.test(wk)) return true;
  if(wk==='bible-web' && fam==='bible-web') return true;
  if(fam===wk) return true;
  return false;
}
function parseToken(tok){
  if(/^\d+$/.test(tok)) return {kind:'num', val:parseInt(tok,10)};
  if(isBibleBook(tok)) return {kind:'book', val:BOOK_ORDER_MAP[tok], raw:tok};
  var low=String(tok).toLowerCase();
  if(isDivineUnit(low)) return {kind:'divine', val:DIVINE_ORDER_MAP[low], raw:tok};
  return {kind:'str', val:tok};
}
function compareLocators(a,b){
  if(!a && !b) return 0; if(!a) return -1; if(!b) return 1;
  var pa=String(a).split(/[:\-]/), pb=String(b).split(/[:\-]/);
  var n=Math.max(pa.length, pb.length);
  for(var i=0;i<n;i++){
    var ta=pa[i], tb=pb[i];
    if(ta===undefined) return -1; if(tb===undefined) return 1;
    var fa=parseToken(ta), fb=parseToken(tb);
    if(fa.kind!==fb.kind){
      var cmp=String(ta).localeCompare(String(tb)); if(cmp!==0) return cmp<0?-1:1; else continue;
    }
    if(fa.kind==='num'){ if(fa.val!==fb.val) return fa.val<fb.val?-1:1; }
    else if(fa.kind==='book'){ if(fa.val!==fb.val) return fa.val<fb.val?-1:1; }
    else if(fa.kind==='divine'){ if(fa.val!==fb.val) return fa.val<fb.val?-1:1; }
    else { var c=String(fa.val).localeCompare(String(fb.val)); if(c!==0) return c<0?-1:1; }
  }
  return 0;
}
// The account (or the server on a pull) keeps its order and its places at the cap.
// Ignore differences in revision, field order and chapter order when comparing content.
function mergeProgress(base, extra, preferExtra){
  const first = sanitizeOpenedUnits(base.opened_units);
  const units = sanitizeOpenedUnits(first.concat(sanitizeOpenedUnits(extra.opened_units)));
  const mode = value => READING_MODES.includes(value.reading_mode) ? value.reading_mode : null;
  const reading = preferExtra ? mode(extra) || mode(base) : mode(base) || mode(extra);
  function later(field){
    const a = typeof base[field] === 'string' ? base[field] : null;
    const b = typeof extra[field] === 'string' ? extra[field] : null;
    return compareLocators(a, b) < 0 ? b : a;
  }
  const furthest = later('furthest_read_locator');
  const ceiling = later('knowledge_ceiling_locator');
  /* 장마다 더 먼 쪽을 남긴다. 새 칸만 달라도 합쳐진다. */
  function mergeUnits(){
    const a = sanitizeUnitFurthest(base.unit_furthest);
    const b = sanitizeUnitFurthest(extra.unit_furthest);
    const out = {...a};
    Object.keys(b).forEach(key => { out[key] = compareLocators(b[key], out[key]) > 0 ? b[key] : out[key]; });
    return out;
  }
  const unitFurthest = mergeUnits();
  if(units.length === first.length && furthest === base.furthest_read_locator &&
      ceiling === base.knowledge_ceiling_locator && reading === mode(base) &&
      JSON.stringify(unitFurthest) === JSON.stringify(sanitizeUnitFurthest(base.unit_furthest))) return base;
  return {...base, opened_units:units, reading_mode:reading,
    furthest_read_locator:furthest, knowledge_ceiling_locator:ceiling,
    unit_furthest:unitFurthest};
}
function loadStore(){
  try{
    var raw=BookAIStorage.getItem(STORAGE_KEY);
    if(raw===null) return {version:VERSION, works:{}};
    var p=JSON.parse(raw);
    if(!p || typeof p!=='object' || p.version!==VERSION || typeof p.works!=='object' || Array.isArray(p.works)) return {version:VERSION, works:{}};
    var out={version:VERSION, works:{}};
    for(var k in p.works){
      if(!Object.prototype.hasOwnProperty.call(p.works,k)) continue;
      const v=p.works[k];
      if(!v || typeof v!=='object') continue;
      // Both fields must be the same nonempty locator. Check its work once.
      const locator=v.furthest_read_locator;
      if(typeof locator!=='string' || !locator || locator!==v.knowledge_ceiling_locator) continue;
      if(!isLocatorCompatibleWithWork(locator,k)) continue;
      out.works[k]={
        furthest_read_locator:locator,
        knowledge_ceiling_locator:locator,
        opened_units:sanitizeOpenedUnits(v.opened_units),
        unit_furthest:sanitizeUnitFurthest(v.unit_furthest),
        reading_mode:READING_MODES.includes(v.reading_mode)?v.reading_mode:null,
        updatedAt:Number(v.updatedAt)||Date.now()
      };
    }
    return out;
  }catch(_){ return {version:VERSION, works:{}}; }
}
function saveStore(store){
  try{ BookAIStorage.setItem(STORAGE_KEY, JSON.stringify(store)); }catch(_){}
}
function getProgress(workKey){
  if(!workKey) return null;
  var s=loadStore(); var w=s.works[workKey]; return w ? {furthest_read_locator:w.furthest_read_locator, knowledge_ceiling_locator:w.knowledge_ceiling_locator, opened_units:(w.opened_units||[]).slice(), unit_furthest:{...(w.unit_furthest||{})}, reading_mode:w.reading_mode||null, updatedAt:w.updatedAt} : null;
}
function advanceProgress(workKey, locator){
  if(!workKey || !locator) return null;
  if(!isLocatorCompatibleWithWork(locator, workKey)) return null;
  var s=loadStore();
  var cur=s.works[workKey]||null;
  var changed=false;
  if(!cur){
    cur={furthest_read_locator:String(locator), knowledge_ceiling_locator:String(locator), opened_units:[], unit_furthest:{}, reading_mode:null, updatedAt:Date.now()};
    s.works[workKey]=cur; changed=true;
  }
  /* 실제로 연 장을 읽은 집합에 기록한다 (furthest 가 뒤로 안 가도 추가). */
  var unit=unitKeyOfLocator(locator);
  if(unit && cur.opened_units.indexOf(unit)<0 && cur.opened_units.length<MAX_OPENED_UNITS){
    cur.opened_units.push(unit); changed=true;
  }
  /* 그 장에서 본 자리만 앞으로 옮긴다. 다른 장의 기록은 건드리지 않는다. */
  if(unit && unitKeyOfLocator(locator)===unit){
    var furthestMap=sanitizeUnitFurthest(cur.unit_furthest);
    var there=typeof furthestMap[unit]==='string'?furthestMap[unit]:null;
    if(!there){
      if(Object.keys(furthestMap).length<MAX_OPENED_UNITS){
        furthestMap[unit]=String(locator); cur.unit_furthest=furthestMap; changed=true;
      }
    } else if(compareLocators(locator, there)>0){
      furthestMap[unit]=String(locator); cur.unit_furthest=furthestMap; changed=true;
    }
  }
  var cmp=compareLocators(locator, cur.furthest_read_locator);
  if(cmp>0){
    cur.furthest_read_locator=String(locator);
    cur.knowledge_ceiling_locator=String(locator);
    cur.updatedAt=Date.now();
    changed=true;
  }
  if(changed){ cur.updatedAt=Date.now(); saveStore(s); }
  return cur;
}
function getOpenedUnits(workKey){
  if(!workKey) return [];
  var s=loadStore(); var w=s.works[workKey]; return w ? (w.opened_units||[]).slice() : [];
}
function getReadingMode(workKey){
  if(!workKey) return null;
  var s=loadStore(); var w=s.works[workKey];
  if(w && w.reading_mode) return w.reading_mode;
  try{
    const mode=BookAIStorage.getItem('storymemory.answerDefault.v1');
    if(READING_MODES.includes(mode))return mode;
  }catch(_){}
  return String(workKey)==='bible-web' ? 'browse' : 'first_read';
}
function setReadingMode(workKey, mode){
  if(!workKey || READING_MODES.indexOf(mode)<0) return null;
  BookAIStorage.setItem('storymemory.answerDefault.v1',mode);
  var s=loadStore();
  var w=s.works[workKey];
  if(!w) return null;
  if(w.reading_mode===mode) return w;
  w.reading_mode=mode; w.updatedAt=Date.now();
  saveStore(s);
  try{window.dispatchEvent(new CustomEvent('bookai-reading-mode-change',{detail:{workKey:workKey,mode:mode}}));}catch(_){}
  return w;
}
function resetProgress(workKey){
  if(!workKey) return;
  var s=loadStore(); if(s.works[workKey]){ delete s.works[workKey]; saveStore(s); }
}
function clearAllProgress(){ try{ BookAIStorage.removeItem(STORAGE_KEY); }catch(_){} }
function getCeiling(workKey){
  var p=getProgress(workKey); return p ? p.knowledge_ceiling_locator : null;
}
function syncVisibleToProgress(){
  try{
    // Hidden startup content is not a reading event.
    if(typeof document!=='undefined'&&document.getElementById?.('reader')&&!document.querySelector('#reader.active'))return null;
    var rc=window.storyMemoryGetReaderContextV1 ? window.storyMemoryGetReaderContextV1() : null;
    if(!rc || !rc.authoritative_reader) return null;
    var wk=rc.current_work_key; if(!wk) return null;
    var latest=rc.visible_locator_end || rc.visible_locator_start; if(!latest) return null;
    return advanceProgress(wk, latest);
  }catch(_){ return null; }
}
window.storyMemoryReadingProgress={ STORAGE_KEY:STORAGE_KEY, VERSION:VERSION, mergeProgress:mergeProgress };
window.storyMemoryGetReadingProgressV1=getProgress;
window.storyMemoryAdvanceReadingProgressV1=advanceProgress;
window.storyMemoryResetReadingProgressV1=resetProgress;
window.storyMemoryClearReadingProgressV1=clearAllProgress;
window.storyMemoryGetKnowledgeCeilingV1=getCeiling;
window.storyMemoryCompareLocatorV1=compareLocators;
window.storyMemorySyncVisibleToProgressV1=syncVisibleToProgress;
window.storyMemoryLocatorWorkFamilyV1=locatorWorkFamily;
window.storyMemoryIsLocatorCompatibleWithWorkV1=isLocatorCompatibleWithWork;
window.storyMemoryUnitKeyOfLocatorV1=unitKeyOfLocator;
window.storyMemoryGetUnitFurthestV1=function(workKey,unitKey){
  if(!workKey) return null;
  var s=loadStore(); var w=s.works[workKey]; if(!w) return null;
  var map=sanitizeUnitFurthest(w.unit_furthest);
  if(unitKey) return typeof map[unitKey]==='string'?map[unitKey]:null;
  return map;
};
window.storyMemoryGetOpenedUnitsV1=getOpenedUnits;
window.storyMemoryGetReadingModeV1=getReadingMode;
window.storyMemorySetReadingModeV1=setReadingMode;
window.__smLocatorProgressR1V1={
  STORAGE_KEY:STORAGE_KEY,
  VERSION:VERSION,
  BIBLE_BOOK_ORDER:BIBLE_BOOK_ORDER,
  READING_MODES:READING_MODES,
  locatorWorkFamily:locatorWorkFamily,
  isLocatorCompatibleWithWork:isLocatorCompatibleWithWork,
  compareLocators:compareLocators,
  unitKeyOfLocator:unitKeyOfLocator,
  getOpenedUnits:getOpenedUnits,
  getReadingMode:getReadingMode,
  getCeiling:getCeiling
};
})();
