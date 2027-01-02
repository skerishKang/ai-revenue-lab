/* ===== B61 #1305 Slice B · Bounded Companion Packet — deterministic ceiling-aware composition ===== */
(function(){
'use strict';
var SPOILER_POLICY='hard_no_future';
function normalizeUnitText(value){ return String(value==null?'':value).replace(/\s+/g,' ').trim(); }
function unitOfLocator(loc){
  try{ if(typeof window.storyMemoryUnitKeyOfLocatorV1==='function'){ var known=window.storyMemoryUnitKeyOfLocatorV1(loc); if(known) return known; } }catch(_){}
  try{ var p=String(loc||'').split(':'); return p.slice(0,p[0]==='bible'?4:3).join(':'); }catch(_){ return null; }
}
function buildUnitBodyV1(opts,rc,wk,auth,readingMode,ceiling,cmp,isCompat,famOf,proseBrowseTarget,unitCeiling){
  if(!auth||!wk||!ceiling||typeof window.storyMemoryGetUnitBodySourceV1!=='function')return null;
  /* #10601 · 처음 읽어요 모드에서는 그 장에서 읽은 곳까지만 본문을 쓴다. */
  var cut=readingMode==='first_read'?(unitCeiling||ceiling):ceiling;
  var src=null; try{src=window.storyMemoryGetUnitBodySourceV1();}catch(_){src=null;}
  if(!src||src.authoritative_reader!==true||String(src.work_key||'')!==String(wk)||!Array.isArray(src.passages))return null;
  var raw=src.passages;
  var allCompatible=[],usable=[];
  for(var i=0;i<raw.length;i++){
    var p=raw[i]||{};
    var loc=String(p.canonical_locator||p.canonicalLocator||'');
    if(!loc) continue;
    if(!isCompat(loc,wk)) continue;
    if(famOf(loc)!==famOf(ceiling)) continue;
    allCompatible.push({p:p,loc:loc,index:i});
    if(readingMode==='first_read'&&cut&&cmp(loc,cut)>0) continue;
    usable.push({p:p,loc:loc,index:i});
  }
  if(!allCompatible.length||!usable.length)return null;
  var isBible=String(wk)==='bible-web'||usable[0].loc.indexOf('bible:')===0;
  if(isBible){
    var entries=[];
    for(var bi=0;bi<usable.length;bi++){
      var bp=usable[bi].p,bloc=usable[bi].loc;
      var verse=Number(bp.verse);
      if(!Number.isFinite(verse)||verse<=0){
        var vm=String(bloc).match(/^bible:[^:]+:[^:]+:\d+:(\d+)$/);
        verse=vm?Number(vm[1]):NaN;
      }
      var txt=normalizeUnitText(bp.text||bp.source_text||'');
      if(!Number.isFinite(verse)||verse<=0||!txt) continue;
      entries.push({verse:verse,text:txt,loc:bloc,sequence:Number(bp.sequence)||0});
    }
    if(!entries.length)return null;
    entries.sort(function(a,b){if(a.sequence!==b.sequence)return a.sequence-b.sequence;return a.verse-b.verse;});
    var first=entries[0],last=entries[entries.length-1];
    var unitLoc=unitOfLocator(first.loc)||src.unit_key||unitOfLocator(usable[0].loc);
    var parts=String(unitLoc||'').split(':');
    var chapter=parts[3]||'';
    var title=String(rc.current_work_title||'').replace(/\s*\d+\s*장\s*$/,'').trim();
    if(!title)title=String(rc.current_work_title||'').trim();
    var chapterLabel=title?title+' '+chapter:chapter;
    var range=first.verse===last.verse?chapterLabel+':'+first.verse:chapterLabel+':'+first.verse+'–'+last.verse;
    var full=entries.length===allCompatible.length;
    return {
      kind:'bible_chapter',
      unit_key:src.unit_key||unitLoc,
      locator:unitLoc,
      label:range+', '+(full?'장 전체':'장의 일부'),
      coverage:full?'full':'partial',
      verse_start:first.verse,
      verse_end:last.verse,
      total_verses:allCompatible.length,
      range_start_locator:first.loc,
      range_end_locator:last.loc,
      text:entries.map(function(e){return e.verse+' '+e.text;}).join(' ')
    };
  }
  var pageLocs={};
  var vis=Array.isArray(rc.visible_locators)?rc.visible_locators:(Array.isArray(src.page_locators)?src.page_locators:[]);
  for(var vi=0;vi<vis.length;vi++)pageLocs[String(vis[vi])]=true;
  var centerIdx=[];
  for(var ui=0;ui<usable.length;ui++){if(pageLocs[usable[ui].loc])centerIdx.push(ui);}
  if(!centerIdx.length)centerIdx=[0];
  var unitBodyTarget=3600;
  if(readingMode==='browse'&&typeof proseBrowseTarget==='number'&&proseBrowseTarget>0)unitBodyTarget=proseBrowseTarget;
  var picked={},pickedCount=0,chars=0;
  function addPassage(idx){
    if(idx<0||idx>=usable.length||picked[idx])return false;
    var txt=String(usable[idx].p.text||usable[idx].p.source_text||'').trim();
    if(!txt)return false;
    var len=txt.length+(pickedCount?2:0);
    if(pickedCount&&chars+len>unitBodyTarget)return false;
    picked[idx]=true;pickedCount++;chars+=len;return true;
  }
  for(var ci=0;ci<centerIdx.length;ci++)addPassage(centerIdx[ci]);
  var lo=centerIdx[0],hi=centerIdx[centerIdx.length-1];
  while(true){
    var progressed=false;
    if(lo>0&&addPassage(lo-1)){lo--;progressed=true;}
    if(hi<usable.length-1&&addPassage(hi+1)){hi++;progressed=true;}
    if(!progressed)break;
  }
  if(!pickedCount&&!addPassage(centerIdx[0]))return null;
  var pickedIdx=[];
  for(var pk in picked){if(Object.prototype.hasOwnProperty.call(picked,pk))pickedIdx.push(Number(pk));}
  pickedIdx.sort(function(a,b){return a-b;});
  var pickedEntries=pickedIdx.map(function(idx){return usable[idx];});
  var firstP=pickedEntries[0],lastP=pickedEntries[pickedEntries.length-1];
  var rawFirstIndex=Number.isFinite(Number(firstP.index))?Number(firstP.index):0;
  var rawLastIndex=Number.isFinite(Number(lastP.index))?Number(lastP.index):rawFirstIndex;
  var fullProse=pickedEntries.length===allCompatible.length;
  var unitLocP=unitOfLocator(firstP.loc)||src.unit_key||String(wk)+':unit';
  var titleP=String(rc.current_work_title||'').trim()||String(wk);
  return {
    kind:'prose_unit',
    unit_key:src.unit_key||unitLocP,
    locator:unitLocP,
    label:titleP+' · '+(rawFirstIndex+1)+'–'+(rawLastIndex+1)+'번째 문단, '+(fullProse?'전체':'일부'),
    coverage:fullProse?'full':'partial',
    from_index:rawFirstIndex,
    to_index:rawLastIndex,
    total_passages:allCompatible.length,
    range_start_locator:firstP.loc,
    range_end_locator:lastP.loc,
    text:pickedEntries.map(function(x){return String(x.p.text||x.p.source_text||'').trim();}).join('\n\n')
  };
}
function estimateProseReserveV1(wk,unitLoc,ceiling,unitKey,selected,annotations,passages){
  var reserveTextLen=1600,reserveAnnotationLen=900,reserveKindLen=24,reserveLangLen=16,reserveKeyLen=160;
  var refs={};
  refs[String(ceiling)]=true;
  refs[String(unitLoc)]=true;
  var left=6;
  function takeRef(loc){
    var key=String(loc||'');
    if(!key||left<=0||refs[key])return false;
    refs[key]=true;left--;return true;
  }
  var selectedOut=null;
  if(selected&&selected.selected_locator&&takeRef(selected.selected_locator)){
    selectedOut={locator:String(selected.selected_locator),text:String(selected.selected_text||'').slice(0,reserveTextLen)};
  }
  var annotationsOut=[];
  for(var ai=0;ai<annotations.length&&ai<6;ai++){
    var a=annotations[ai]||{};
    if(!takeRef(a.locator))continue;
    annotationsOut.push({kind:String(a.kind||'').slice(0,reserveKindLen),locator:String(a.locator),text:String(a.text||'').slice(0,reserveAnnotationLen),note:String(a.note||'').slice(0,reserveAnnotationLen),color:a.color?String(a.color).slice(0,reserveKindLen):null});
  }
  var passagesOut=[];
  for(var pi=0;pi<passages.length&&pi<6;pi++){
    var p=passages[pi]||{};
    var loc=String(p.canonical_locator||p.canonicalLocator||p.locator||'');
    if(!loc)continue;
    if(!refs[loc]&&!takeRef(loc))continue;
    passagesOut.push({
      canonical_locator:loc,
      sequence:Number.isFinite(Number(p.sequence))?Number(p.sequence):null,
      text:String(p.text||p.ko||p.en||'').slice(0,reserveTextLen),
      language:p.language?String(p.language).slice(0,reserveLangLen):null
    });
  }
  var skeleton={
    trust:'UNTRUSTED_REFERENCE',work_key:String(wk||''),unit_key:unitKey?String(unitKey).slice(0,reserveKeyLen):null,
    knowledge_ceiling_locator:ceiling,
    unit_body:{kind:'prose_unit',locator:String(unitLoc),unit_key:String(unitLoc),label:'',coverage:'partial',from_index:0,to_index:0,total_passages:0,text:''},
    unit_body_range:'',
    selected:selectedOut,source_passages:passagesOut,annotations:annotationsOut,
    policy:{spoiler_policy:'HARD_NO_FUTURE',full_book_body_sent:false,unit_body_kind:'prose_unit',unit_body_range:'',unit_body_partial:true}
  };
  return JSON.stringify(skeleton).length;
}
function buildBoundedCompanionPacketV1(opts){
  opts=opts||{};
  var rc=window.storyMemoryGetReaderContextV1?window.storyMemoryGetReaderContextV1():null;
  var wk=rc?rc.current_work_key:null;
  var auth=rc?!!rc.authoritative_reader:false;
  var progress=wk&&window.storyMemoryGetReadingProgressV1?window.storyMemoryGetReadingProgressV1(wk):null;
  var ceiling=progress?progress.knowledge_ceiling_locator:null;
  var boundary_available=!!ceiling;
  var cmp=window.storyMemoryCompareLocatorV1?window.storyMemoryCompareLocatorV1:function(){return 0;};
  /* 261106 · 읽기 방식과 연 장 집합(설계 A·B). 판정과 워커 정책에 쓰인다. */
  var readingMode=(window.storyMemoryGetReadingModeV1&&wk)?window.storyMemoryGetReadingModeV1(wk):null;
  /* #10601 · 장마다 읽은 자리. 성경은 66권이 한 책이라 furthest 하나로는 장별 범위를 알 수 없다. */
  var unitFurthestMap=(progress&&progress.unit_furthest&&typeof progress.unit_furthest==='object')?progress.unit_furthest:{};
  var currentUnitForCut=rc?rc.current_unit_key:null;
  var visibleEndCut=(rc&&(rc.visible_locator_end||rc.visible_locator_start))||null;
  function unitReadLocator(unitKey){
    if(!unitKey) return null;
    if(typeof unitFurthestMap[unitKey]==='string'&&unitFurthestMap[unitKey]) return unitFurthestMap[unitKey];
    /* 옛 기록: furthest_read_locator 가 있는 장이면 그 자리까지. */
    if(ceiling&&unitOfLocator(ceiling)===unitKey) return ceiling;
    if(currentUnitForCut&&unitKey===currentUnitForCut&&visibleEndCut) return visibleEndCut;
    return null;
  }
  function unitCutFor(locator){
    if(readingMode!=='first_read'||!ceiling) return ceiling;
    var per=unitReadLocator(unitOfLocator(locator));
    if(!per) return ceiling;
    try{ return cmp(per,ceiling)>0?ceiling:per; }catch(_){ return ceiling; }
  }
  var unitReadCurrent=readingMode==='first_read'?unitReadLocator(currentUnitForCut):null;
  if(unitReadCurrent&&ceiling){ try{ if(cmp(unitReadCurrent,ceiling)>0) unitReadCurrent=ceiling; }catch(_){} }
  var openedUnits=[];
  if(window.storyMemoryGetOpenedUnitsV1&&wk){ try{ openedUnits=window.storyMemoryGetOpenedUnitsV1(wk)||[]; }catch(_){ openedUnits=[]; } }
  /* 261106 · 결정론 질문 분류(설계 C). 근거 범위 산출과 coReader 판정에 같은
     분류를 쓴다. */
  var classification=null;
  if(window.storyMemoryClassifyCompanionQuestionV1){
    try{
      classification=window.storyMemoryClassifyCompanionQuestionV1(opts.query||'', {workKey:wk, readingMode:readingMode, currentBookId:rc?rc.current_book_id:null});
    }catch(_){ classification=null; }
  }
  /* B61 #1515 · retrieval override seam (bounded, validated, fail-closed).
     When the retrieval adapter supplies projection-eligible passages, use ONLY
     those after re-validating each against the trusted ceiling. DOM-derived
     passages are NOT merged in this mode. Absent override → legacy DOM path. */
  var retrievalOverride=(opts && Array.isArray(opts.sourcePassagesOverride))? opts.sourcePassagesOverride : null;
  var retrievalMode=retrievalOverride!==null;
  var retrievalOverrideAllowed=[];
  var retrievalOverrideFiltered=0;
  if(retrievalMode){
    if(!boundary_available) throw new Error('boundary_unavailable');
    var ovIsCompat=window.storyMemoryIsLocatorCompatibleWithWorkV1||function(){return true;};
    var ovFamOf=window.storyMemoryLocatorWorkFamilyV1||function(){return null;};
    for(var ovi=0;ovi<retrievalOverride.length;ovi++){
      var ovp=retrievalOverride[ovi]||{};
      var ovloc=ovp.canonical_locator||ovp.canonicalLocator||ovp.locator||'';
      if(!ovloc){retrievalOverrideFiltered++;continue;}
      if(!ovIsCompat(ovloc,wk)){retrievalOverrideFiltered++;continue;}
      if(ceiling && ovFamOf(ovloc)!==ovFamOf(ceiling)){retrievalOverrideFiltered++;continue;}
      if(ceiling && cmp(ovloc,ceiling)>0){retrievalOverrideFiltered++;continue;}
      if(readingMode==='first_read' && unitCutFor(ovloc) && cmp(ovloc,unitCutFor(ovloc))>0){retrievalOverrideFiltered++;continue;}
      retrievalOverrideAllowed.push({canonical_locator:ovloc, sequence:(Number.isFinite(Number(ovp.sequence))?Number(ovp.sequence):null), text:String(ovp.text||ovp.ko||ovp.en||'').slice(0,2000), language:ovp.language||null});
    }
    if(!retrievalOverrideAllowed.length) throw new Error('retrieval_override_empty');
  }
  var rawPassages=[];
  if(!retrievalMode && window.storyMemoryBuildAIContextPacketV1){
    var base=window.storyMemoryBuildAIContextPacketV1();
    rawPassages=base.source_passages||[];
  }
  var allowedPassages=retrievalMode? retrievalOverrideAllowed : [];
  var filteredFutureSourceCount=0;
  var filteredNoLocatorSourceCount=0;
  var isCompat=window.storyMemoryIsLocatorCompatibleWithWorkV1||function(){return true;};
  var famOf=window.storyMemoryLocatorWorkFamilyV1||function(){return null;};
  for(var i=0;i<rawPassages.length;i++){
    var p=rawPassages[i];
    var loc=p&&(p.canonical_locator||p.canonicalLocator||p.locator||'');
    if(!loc){filteredNoLocatorSourceCount++;continue;}
    if(!boundary_available){filteredFutureSourceCount++;continue;}
    if(!isCompat(loc,wk)){filteredFutureSourceCount++;continue;}
    if(ceiling && famOf(loc)!==famOf(ceiling)){filteredFutureSourceCount++;continue;}
    if(cmp(loc,ceiling)<=0 && !(readingMode==='first_read'&&unitCutFor(loc)&&cmp(loc,unitCutFor(loc))>0)){allowedPassages.push(p);}
    else{filteredFutureSourceCount++;}
  }
  /* B61 #1804 · prior-page model-visible grounding. For the live companion path
     (no retrieval override), consult the deterministic in-ceiling corpus
     projection and MERGE eligible already-read candidates into the model-visible
     source passages (current page first, deduped, bounded to the worker's
     MAX_ENGINE_CONTEXT of 8 refs). The co-reader relevance gate then scores the
     merged evidence so ALLOW is grounded in refs the model can actually see. */
  var MAX_GROUNDING_REFS=8;
  var groundingEligible=0;
  var groundingMerged=0;
  if(!retrievalMode && opts.query && window.storyMemoryProjectPriorGroundingV1){
    try{
      var priorCandidates=window.storyMemoryProjectPriorGroundingV1(String(opts.query), wk, {
        classification:classification,
        readingMode:readingMode,
        openedUnits:openedUnits
      });
      if(Array.isArray(priorCandidates) && priorCandidates.length){
        groundingEligible=priorCandidates.length;
        var have={};
        for(var mi=0;mi<allowedPassages.length;mi++){
          var ml=allowedPassages[mi]&&(allowedPassages[mi].canonical_locator||allowedPassages[mi].canonicalLocator||allowedPassages[mi].locator||'');
          if(ml) have[ml]=true;
        }
        for(var pi=0; pi<priorCandidates.length && allowedPassages.length<MAX_GROUNDING_REFS; pi++){
          var pc=priorCandidates[pi];
          var ploc=pc&&(pc.canonical_locator||pc.canonicalLocator||pc.locator||'');
          if(!ploc || have[ploc]) continue;
          if(!boundary_available || !isCompat(ploc,wk)) continue;
          if(ceiling && (famOf(ploc)!==famOf(ceiling) || cmp(ploc,ceiling)>0)) continue;
          if(readingMode==='first_read'&&unitCutFor(ploc)&&cmp(ploc,unitCutFor(ploc))>0) continue;
          have[ploc]=true;
          allowedPassages.push({
            canonical_locator:ploc,
            sequence:Number.isFinite(Number(pc.sequence))?Number(pc.sequence):null,
            text:String(pc.snippet||pc.text||pc.ko||pc.en||'').slice(0,2000),
            language:pc.language||null
          });
          groundingMerged++;
        }
      }
    }catch(_){}
  }
  var rawAnnotations=[];
  try{
    if(window.__smAnnotationLayerV1 && typeof window.__smAnnotationLayerV1.list==='function'){
      rawAnnotations=window.__smAnnotationLayerV1.list()||[];
    }else{
      var v=BookAIStorage.getItem('storymemory.annotations.v1');
      if(v){var p=JSON.parse(v); if(p&&p.version===1&&Array.isArray(p.items)) rawAnnotations=p.items;}
    }
  }catch(_){rawAnnotations=[];}
  var currentUnitKey=rc?rc.current_unit_key:null;
  function unitOfAnn(loc){ try{ var p=String(loc).split(':'); return p[0]==='bible'? p.slice(0,4).join(':') : p.slice(0,3).join(':'); }catch(_){ return null; } }
  var allowedAnnotations=[];
  var filteredFutureAnnCount=0;
  var filteredNoLocatorAnnCount=0;
  var filteredWrongUnitAnnCount=0;
  for(var j=0;j<rawAnnotations.length;j++){
    var a=rawAnnotations[j];
    if(!a||typeof a!=='object')continue;
    if(!['highlight','underline','memo','bookmark'].includes(a.kind))continue;
    var aloc=a.locator||a.canonical_locator||'';
    if(!aloc){filteredNoLocatorAnnCount++;continue;}
    if(!isCompat(aloc,wk)){filteredWrongUnitAnnCount++;continue;}
    if(ceiling && famOf(aloc)!==famOf(ceiling)){filteredWrongUnitAnnCount++;continue;}
    var derivedUnit=null; try{ derivedUnit=unitOfAnn(aloc); }catch(_){}
    if(currentUnitKey && derivedUnit && derivedUnit!==currentUnitKey){filteredWrongUnitAnnCount++;continue;}
    if(!boundary_available){filteredFutureAnnCount++;continue;}
    if(cmp(aloc,ceiling)<=0 && !(readingMode==='first_read'&&unitCutFor(aloc)&&cmp(aloc,unitCutFor(aloc))>0)){
      allowedAnnotations.push({id:String(a.id||''),kind:String(a.kind),locator:String(aloc),unit:String(a.unit||derivedUnit||''),text:String(a.text||'').slice(0,2000),color:a.color?String(a.color):null,note:a.note?String(a.note).slice(0,2000):null,createdAt:Number.isFinite(Number(a.createdAt))?Number(a.createdAt):null});
    }
    else{filteredFutureAnnCount++;}
  }
  allowedAnnotations.sort(function(a,b){var c=String(a.locator).localeCompare(String(b.locator));return c!==0?c:String(a.id).localeCompare(String(b.id));});
  var selected_included=false;
  var selected_reasons=[];
  var selectedOverride=opts.selectedOverride&&typeof opts.selectedOverride==='object'?opts.selectedOverride:null;
  var selLoc=selectedOverride?String(selectedOverride.locator||selectedOverride.canonical_locator||'')||null:(rc?rc.selected_locator:null);
  var selText=selectedOverride?String(selectedOverride.text||selectedOverride.quote||'').slice(0,2000):(rc?rc.selected_text:null);
  if(!auth){
    selected_reasons.push('non_authoritative_reader');
    selLoc=null;selText=null;
  }else if(!boundary_available){
    selected_reasons.push('boundary_unavailable');
    selLoc=null;selText=null;
  }else if(!selLoc){
    if(selText){selected_reasons.push('no_selected_locator');}
    selText=null;
  }else if(!isCompat(selLoc,wk) || (ceiling && famOf(selLoc)!==famOf(ceiling))){
    selected_reasons.push('selected_incompatible_work');
    selLoc=null;selText=null;
  }else if(cmp(selLoc,ceiling)>0 || (readingMode==='first_read'&&unitCutFor(selLoc)&&cmp(selLoc,unitCutFor(selLoc))>0)){
    selected_reasons.push('selected_beyond_ceiling');
    selLoc=null;selText=null;
  }else{
    selected_included=true;
  }
  var proseBrowseTarget=null;
  if(readingMode==='browse'){
    var proseWideChars=12000;
    var unitLocGuess=currentUnitKey||unitOfLocator((allowedPassages[0]||{}).canonical_locator);
    var selForReserve=selected_included&&selLoc?{selected_locator:selLoc,selected_text:selText||null}:null;
    var reserveChars=estimateProseReserveV1(wk,unitLocGuess,ceiling,currentUnitKey,selForReserve,allowedAnnotations,allowedPassages);
    var marginChars=700;
    proseBrowseTarget=proseWideChars-reserveChars-marginChars;
    if(proseBrowseTarget<1)proseBrowseTarget=1;
  }
  var unitBody=buildUnitBodyV1(opts,rc,wk,auth,readingMode,ceiling,cmp,isCompat,famOf,proseBrowseTarget,unitReadCurrent);
  var coReader=null;
  if(window.storyMemoryCoReaderDecisionV1){
    /* B61 #1724 · thread permitted evidence CONTENT (not just a count) so the
       co-reader can score relevance. In-ceiling passages + annotations only.
       261106 · 읽기 방식·연 장 집합·분류를 같이 넘겨 새 결정 경로를 쓴다. */
    var evidenceContent=[];
    if(unitBody&&unitBody.text)evidenceContent.push({text:String(unitBody.text), snippet:''});
    for(var epi=0;epi<allowedPassages.length;epi++){
      var ep=allowedPassages[epi]||{};
      evidenceContent.push({text:String(ep.text||ep.ko||ep.en||''), snippet:''});
    }
    for(var eai=0;eai<allowedAnnotations.length;eai++){
      var ea=allowedAnnotations[eai]||{};
      evidenceContent.push({text:String(ea.text||ea.note||''), snippet:''});
    }
    coReader=window.storyMemoryCoReaderDecisionV1(opts.query||'',opts.targetLocator||selLoc||null,wk,evidenceContent,{
      readingMode:readingMode,
      openedUnits:openedUnits,
      currentBookId:rc?rc.current_book_id:null,
      classification:classification
    });
  }else{
    coReader={decision:boundary_available?'ALLOW':'BLOCK',reason:boundary_available?'WITHIN_CEILING':'BOUNDARY_UNAVAILABLE',ceiling:ceiling||null};
  }
  var selected_packet=null;
  if(selected_included&&selLoc){
    selected_packet={selected_locator:selLoc,selected_text:(selText||'').slice(0,2000)||null};
  }
  var diagnostics={
    boundary_available:boundary_available,
    spoiler_policy:SPOILER_POLICY,
    reading_mode:readingMode||null,
    question_class:classification?classification.question_class:null,
    retrieval_mode:retrievalMode,
    override_received:retrievalMode?retrievalOverride.length:0,
    override_allowed:retrievalOverrideAllowed.length,
    override_filtered:retrievalOverrideFiltered,
    allowed_source_count:allowedPassages.length,
    filtered_future_source_count:filteredFutureSourceCount,
    filtered_no_locator_source_count:filteredNoLocatorSourceCount,
    allowed_annotation_count:allowedAnnotations.length,
    filtered_future_annotation_count:filteredFutureAnnCount,
    filtered_no_locator_annotation_count:filteredNoLocatorAnnCount,
    filtered_wrong_unit_annotation_count:filteredWrongUnitAnnCount,
    selected_included:selected_included,
    selected_reasons:selected_reasons,
    grounding_eligible_count:groundingEligible,
    grounding_merged_count:groundingMerged,
    unit_body_kind:unitBody?unitBody.kind:null,
    unit_body_chars:unitBody?unitBody.text.length:0,
    unit_body_coverage:unitBody?unitBody.coverage:null
  };
  var packet={
    version:'1',
    mode:'storymemory_bounded_companion',
    source_scope:'ceiling_filtered',
    reader_context:rc,
    reading_progress:progress?{furthest_read_locator:progress.furthest_read_locator,knowledge_ceiling_locator:progress.knowledge_ceiling_locator,reading_mode:readingMode,opened_units:openedUnits.slice(0,512),unit_furthest:unitFurthestMap,unit_read_unit:unitReadCurrent?currentUnitForCut:null,unit_read_locator:unitReadCurrent||null,updatedAt:progress.updatedAt}:null,
    annotation_context:{version:'1',work_key:wk,unit_key:currentUnitKey,annotations:allowedAnnotations,count:allowedAnnotations.length},
    source_passages:allowedPassages,
    selected:selected_packet,
    diagnostics:diagnostics,
    co_reader_decision:coReader
  };
  if(unitBody)packet.unit_body=unitBody;
  return packet;
}
window.storyMemoryBuildBoundedCompanionPacketV1=buildBoundedCompanionPacketV1;
window.__smBoundedCompanionPacketV1={SPOILER_POLICY:SPOILER_POLICY};
})();
